import argparse
import logging

import time
import os
from sys import stdout, platform

import re
import pyotp

from selenium import webdriver
from selenium.common.exceptions import (NoSuchElementException,
                                        ElementNotInteractableException,
                                        TimeoutException)
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait as Wait
from selenium.webdriver.support import expected_conditions as EC

USER_AGENT  = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36"
LOGIN_URL   = "https://www.noip.com/login"
HOST_URL    = "https://my.noip.com/dns/records"
OTP_LENGTH  = 6
LEFT_DAYS   = 7  # days to expire threshold to trigger renewal
SCREENSHOTS_PATH    = "screenshots"

os.makedirs(SCREENSHOTS_PATH, exist_ok=True)

# Set up logging
logger = logging.getLogger(__name__)

logFormatter = logging.Formatter(
    "%(name)-12s %(asctime)s %(levelname)-8s %(filename)s:%(funcName)s %(message)s"
)
consoleHandler = logging.StreamHandler(stdout)
consoleHandler.setFormatter(logFormatter)
logger.addHandler(consoleHandler)


class NoIPUpdater:
    def __init__(
        self,
        username: str,
        password: str,
        totp_secret: str,
        https_proxy: str = None,
    ):
        self.username = username
        self.password = password
        self.totp_secret = totp_secret
        self.https_proxy = https_proxy
        self.browser = self._init_browser()

    def _init_browser(self, page_load_timeout: int = 90):
        # Setup browser options
        logger.debug("Initializing browser...")
        options = webdriver.ChromeOptions()

        # Avoids shared memory issues
        options.add_argument("disable-features=VizDisplayCompositor")
        options.add_argument("no-sandbox")  # Bypass OS security model
        options.add_argument("window-size=1920x1080")  # Set window size
        options.add_argument(f"user-agent={USER_AGENT}")  # Set user agent

        if platform.startswith(("linux", "freebsd", "aix")):
            options.add_argument("headless")  # Run in headless mode

        if self.https_proxy:
            options.add_argument("proxy-server=" + self.https_proxy)

        browser = webdriver.Chrome(options=options)

        logger.debug(f"Setting page load timeout to: {page_load_timeout}")
        browser.set_page_load_timeout(page_load_timeout)
        
        return browser

    def _fill_credentials(self):
        logger.info("Filling username and password...")
        ele_usr = self.browser.find_element("name", "username")
        ele_pwd = self.browser.find_element("name", "password")
        try:
            ele_usr.send_keys(self.username)
            ele_pwd.send_keys(self.password)
        except (NoSuchElementException, ElementNotInteractableException) as e:
            logger.error(
                f"Error filling credentials: {e}, element: {ele_usr or ele_pwd}")
            raise Exception(f"Failed while inserting credentials: {e}")

    def _solve_captcha(self):
        logger.info("Solving captcha...")
        try:
            if logger.level == logging.DEBUG:
                self.browser.save_screenshot(f"{SCREENSHOTS_PATH}/captcha_screen.png")
            btn = self.browser.find_element(By.ID, "clogs-captcha-button")
            btn.click()
        except (NoSuchElementException, ElementNotInteractableException) as e:
            logger.error(f"Error clicking captcha button: {e}")
            raise Exception(f"Failed while trying to solve captcha: {e}")
        except Exception:
            pass
        
        try:
            Wait(self.browser, 15).until(EC.any_of(
                EC.presence_of_element_located((By.ID, "totp-input")),
                EC.presence_of_element_located((By.XPATH, "//input[@value='Verify']")),
                EC.url_contains("/two-factor"),
                EC.url_contains("/mfa"),
            ))
        except TimeoutException:
            try:
                # bypass handler
                if self.browser.find_elements(By.ID, "clogs"):
                    self.browser.execute_script(
                        "try{window.grecaptcha=undefined;}catch(e){};"
                        "document.getElementById('clogs').submit();"
                    )
            except Exception:
                pass

    def _fill_otp(self):
        logger.info("Filling OTP...")
        if logger.level == logging.DEBUG:
            self.browser.save_screenshot(f"{SCREENSHOTS_PATH}/otp_screen.png")

        # --- Wait until OTP UI is visible (no invalid EC.* calls) ---
        try:
            try:
                cond = EC.any_of(
                    EC.presence_of_element_located((By.ID, "totp-input")),
                    EC.presence_of_element_located((By.XPATH, "//input[@value='Verify']")),
                    EC.presence_of_element_located((By.XPATH, "//*[contains(., 'Two-Factor') or contains(., 'verification code')]")),
                )
            except AttributeError:
                # Fallback for Selenium lacking EC.any_of
                def cond(driver):
                    xps = [
                        "//*[@id='totp-input']",
                        "//input[@value='Verify']",
                        "//*[contains(., 'Two-Factor') or contains(., 'verification code')]",
                    ]
                    return any(driver.find_elements(By.XPATH, xp) for xp in xps)

            Wait(self.browser, 20).until(cond)
        except TimeoutException:
            if self.browser.find_elements(By.ID, "clogs"):
                time.sleep(2)  # still on login; give it a brief moment
            else:
                logger.error("OTP challenge not visible.")
                raise Exception("Failed while filling OTP: challenge not present")

        # --- Generate OTP and fill ---
        otp = pyotp.TOTP(self.totp_secret).now()

        def _scroll(el):
            try: self.browser.execute_script("arguments[0].scrollIntoView({block:'center'});", el)
            except Exception: pass

        # 1) Multi-input in #totp-input
        try:
            box = self.browser.find_element(By.ID, "totp-input")
            inputs = box.find_elements(By.CSS_SELECTOR, "input")
            if inputs:
                for i, el in enumerate(inputs[:OTP_LENGTH]):
                    _scroll(el); el.clear(); el.send_keys(otp[i])
            else:
                raise NoSuchElementException
        except NoSuchElementException:
            # 2) Single input fallbacks
            for by, sel in [
                (By.NAME, "otp"),
                (By.CSS_SELECTOR, "input[name='otp']"),
                (By.XPATH, "//input[@autocomplete='one-time-code' or @inputmode='numeric']"),
                (By.XPATH, "//input[contains(translate(@id,'OTP','otp'),'otp') or contains(translate(@name,'OTP','otp'),'otp')]"),
            ]:
                try:
                    el = self.browser.find_element(by, sel)
                    _scroll(el); el.clear(); el.send_keys(otp)
                    break
                except NoSuchElementException:
                    continue
            else:
                logger.error("OTP inputs not found (headless?).")
                try:
                    self.browser.save_screenshot(f"{SCREENSHOTS_PATH}/otp_not_found.png")
                    with open(f"{SCREENSHOTS_PATH}/otp_page.html", "w", encoding="utf-8") as f:
                        f.write(self.browser.page_source)
                except Exception:
                    pass
                raise Exception("Failed while filling OTP: inputs not found")

        # Click Verify
        try:
            btn = self.browser.find_element(By.XPATH, "//input[@value='Verify' or (@type='submit' and (contains(@value,'Verify') or contains(@aria-label,'Verify')))]")
            _scroll(btn); btn.click()
        except Exception as e:
            logger.error(f"Error clicking verify button: {e}")
            raise Exception(f"Failed while verifying OTP: {e}")

    def login(self):
        logger.info(f"Opening {LOGIN_URL} ...")
        self.browser.get(LOGIN_URL)
        if logger.level == logging.DEBUG:
            self.browser.save_screenshot(f"{SCREENSHOTS_PATH}/login_start_screen.png")

        logger.info("Logging in...")
        self._fill_credentials()
        self._solve_captcha()
        self._fill_otp()

        # --- Wait for post-login redirect/home indicators ---
        timeout = 30
        try:
            old_url = self.browser.current_url
            Wait(self.browser, timeout).until(
                EC.any_of(
                    EC.presence_of_element_located((By.CSS_SELECTOR, ".account-user")),
                    EC.presence_of_element_located((By.XPATH, "//span[normalize-space()='Account Name']")),
                    EC.url_changes(old_url),
                    EC.url_contains("/account"),
                    EC.url_contains("/dashboard"),
                    EC.title_contains("Account")
                )
            )

            # Optional: tiny wait for the account panel to render fully
            try:
                Wait(self.browser, timeout).until(
                    EC.presence_of_element_located((By.XPATH, "//*[contains(., 'Two-Factor Authentication')]"))
                )
            except Exception:
                pass

        except TimeoutException:
            logger.warning("Post-login redirect not detected within timeout; continuing.")
            try:
                self.browser.save_screenshot(f"{SCREENSHOTS_PATH}/post_login_timeout.png")
                with open(f"{SCREENSHOTS_PATH}/post_login.html", "w", encoding="utf-8") as f:
                    f.write(self.browser.page_source)
            except Exception:
                pass
        if logger.level == logging.DEBUG:
            time.sleep(1)
            self.browser.save_screenshot(f"{SCREENSHOTS_PATH}/login_end_screen.png")

    def open_hosts_page(self):
        logger.info(f"Opening {HOST_URL} ...")

        try:
            self.browser.get(HOST_URL)

            # 1) Wait for document.readyState == 'complete'
            timeout = 30
            Wait(self.browser, timeout).until(
                lambda d: d.execute_script("return document.readyState") == "complete"
            )

            # 2) Wait until one of the "host containers"
            try:
                Wait(self.browser, timeout).until(EC.any_of(
                    EC.presence_of_element_located((By.XPATH, "//div[starts-with(@id,'expiration-banner-hostname-')]")),
                    EC.presence_of_element_located((By.XPATH, "//div[contains(@class,'zone-record') and @data-name]")),
                    EC.presence_of_element_located((By.XPATH, "//td[@data-title='Host']"))
                ))
            except TimeoutException:
                logger.warning("Page ready but no host elements detected yet.")
                self.browser.save_screenshot(f"{SCREENSHOTS_PATH}/hosts_page_not_ready.png")
                try:
                    with open(f"{SCREENSHOTS_PATH}/page_open_hosts.html", "w", encoding="utf-8") as f:
                        f.write(self.browser.page_source)
                except Exception:
                    pass

        except TimeoutException as e:
            logger.error(f"The process has timed out: {e}")
            self.browser.save_screenshot(f"{SCREENSHOTS_PATH}/hosts_page_timeout_screen.png")
        except Exception as e:
            logger.error(f"Unexpected error opening hosts page: {e}")

    def get_hosts(self) -> list:
        # Prefer NEW UI banners first
        banners = self.browser.find_elements(
            By.XPATH, "//div[starts-with(@id, 'expiration-banner-hostname-')]"
        )
        if banners:
            return banners

        # Records UI fallback: pick rows that show an expiration popover-info
        rows = self.browser.find_elements(
            By.XPATH,
            "//div[contains(@class,'zone-record') and .//*[contains(@class,'popover-info')]]"
        )
        if rows:
            return rows

        # OLD UI fallback (original behavior)
        host_tds = self.browser.find_elements(By.XPATH, "//td[@data-title='Host']")
        if not host_tds:
            with open(f"{SCREENSHOTS_PATH}/page.html", "w", encoding="utf-8") as f:
                f.write(self.browser.page_source)
            raise Exception("No hosts or host table rows not found")
        return host_tds
    
    def get_host_expiration_days(self, host):
        # NEW UI: banner <div id="expiration-banner-hostname-..."> with <h4> "Expires in N days - ..."
        try:
            if (host.tag_name or "").lower() == "div" and (host.get_attribute("id") or "").startswith("expiration-banner-hostname-"):
                try:
                    txt = (host.find_element(By.XPATH, ".//h4").text or "").strip()
                except NoSuchElementException:
                    txt = (host.text or "").strip()
                m = re.search(r"Expires\s+in\s+(\d+)\s+days", txt, flags=re.I)
                return int(m.group(1)) if m else 0
        except Exception:
            pass

        # Legacy/Records UI: popover-info icon now often is a <span> with title="Expires in 7 days"
        try:
            node = host.find_element(
                By.XPATH,
                ".//*[contains(@class,'popover-info') and (self::span or self::a)]"
            )
            title = (node.get_attribute("title")
                    or node.get_attribute("data-original-title")
                    or node.get_attribute("data-tippy-content")
                    or "")
            m = re.search(r"(\d+)", title)
            if m:
                return int(m.group(1))
        except NoSuchElementException:
            logger.warning("Could not find expiration days element. Assuming due (0).")
            return 0

        raise Exception("Expiration days label does not match the expected pattern")

    def update_host(self, host_button, host_name):
        logger.info(f"Updating {host_name}")
        host_button.click()
        time.sleep(1)
        try:
            upgrade_element = self.browser.find_element(By.XPATH, "//h2[@class='big']")
            intervention = (upgrade_element.text or "").strip() == "Upgrade Now"
        except NoSuchElementException:
            intervention = False
        except Exception as e:
            logger.error(f"An unexpected error occurred: {e}")
            intervention = False
            
        if intervention:
            raise Exception(
                f"Manual intervention required for host {host_name}. Upgrade text detected."
            )
        stub = re.sub(r"[^\w.\-]+", "_", (host_name or "").strip()) or "host"
        self.browser.save_screenshot(f"{SCREENSHOTS_PATH}/{stub}_success_screen.png")

    def get_host_link(self, host):
        # NEW UI: return the <h4> element inside banner (contains 'Expires in N days - hostname')
        try:
            if (host.tag_name or "").lower() == "div" and (host.get_attribute("id") or "").startswith("expiration-banner-hostname-"):
                try:
                    return host.find_element(By.XPATH, ".//h4")
                except NoSuchElementException:
                    return host
        except Exception:
            pass

        # Records UI: fallback to any element that holds the name column
        try:
            return host.find_element(By.XPATH, ".//*[contains(@class,'grid-4')][contains(@class,'offset-8')]/preceding::div[contains(@class,'grid-4')][contains(@class,'offset-2')][1]")
        except NoSuchElementException:
            # OLD UI (original behavior)
            return host.find_element(
                By.XPATH, ".//a[contains(@class, 'link-info') and contains(@class, 'cursor-pointer')]"
            )

    def get_host_button(self, host):
        # NEW UI: Confirm button lives inside the banner div
        try:
            if (host.tag_name or "").lower() == "div" and (host.get_attribute("id") or "").startswith("expiration-banner-hostname-"):
                try:
                    return host.find_element(
                        By.CSS_SELECTOR,
                        "button.btn.btn-success.btn-thirtyfive.d-flex.align-items-center"
                    )
                except NoSuchElementException:
                    pass
                try:
                    return host.find_element(
                        By.XPATH,
                        ".//button[contains(@hx-get,'/ajax/host/') and contains(@hx-get,'/touch')]"
                    )
                except NoSuchElementException:
                    pass
                try:
                    return host.find_element(
                        By.XPATH,
                        ".//button[contains(@class,'btn-success') and contains(@class,'btn-thirtyfive')]"
                    )
                except NoSuchElementException:
                    pass
                return host.find_element(
                    By.XPATH,
                    ".//button[normalize-space()='Confirm' or contains(normalize-space(.),'Confirm')]"
                )
        except Exception:
            pass

        # OLD UI fallback (kept for backward compat)
        return host.find_element(
            By.XPATH,
            ".//following-sibling::td[contains(@class, 'text-right-md')]/button[contains(@class, 'btn-success')]"
        )

    def update_hosts(self):
        self.open_hosts_page()
        time.sleep(3)

        def _sanitize(name: str) -> str:
            return (re.sub(r"[^\w.\-]+", "_", (name or "").strip()) or "host")

        def _extract_hostname(raw_text: str, host_el) -> str:
            t = (raw_text or "").strip()
            m = re.search(r"-\s*([\w.\-]+)$", t)
            if m:
                return m.group(1)
            bid = host_el.get_attribute("id") or ""
            m = re.search(r"^expiration-banner-hostname-(.+)$", bid)
            if m:
                return m.group(1).strip()
            return t or "host"

        hosts = self.get_hosts()
        for host in hosts:
            link_elem = self.get_host_link(host)
            host_name = _extract_hostname((link_elem.text or ""), host)
            file_stub = _sanitize(host_name)

            days = self.get_host_expiration_days(host)
            logger.info(f"{host_name} - expiration days: {days}")

            if days <= LEFT_DAYS:
                logger.info(f"Host {host_name} is about to expire, confirming host..")
                host_button = self.get_host_button(host)
                try:
                    self.update_host(host_button, host_name)
                    logger.info(f"Host confirmed: {host_name}")
                finally:
                    self.browser.save_screenshot(f"{SCREENSHOTS_PATH}/{file_stub}_results_screen.png")
            else:
                logger.info(
                    f"Host {host_name} is yet not due, remaining days to expire: {days}"
                )

    def run(self) -> int:
        return_code = 0
        try:
            self.login()
            self.update_hosts()
        except Exception as e:
            logger.error(f"An error has ocurred while Robot was running: {e}")
            self.browser.save_screenshot(f"{SCREENSHOTS_PATH}/run_completed_with_exception_screen.png")
            return_code = 1
        finally:
            self.browser.quit()
        return return_code


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        prog="noip DDNS auto renewer",
        description=f"Renews each of the no-ip DDNS hosts that are below {LEFT_DAYS} days to expire period",
    )
    parser.add_argument("-u", "--username", required=True)
    parser.add_argument("-p", "--password", required=True)
    parser.add_argument("-s", "--totp-secret", required=True)
    parser.add_argument("-t", "--https-proxy", required=False)
    parser.add_argument("-d", "--debug", type=bool,
                        default=False, required=False)
    args = vars(parser.parse_args())

    # Set debug level
    logger.setLevel(logging.DEBUG if args["debug"] else logging.INFO)

    NoIPUpdater(
        args["username"],
        args["password"],
        args["totp_secret"],
        args["https_proxy"],
    ).run()
