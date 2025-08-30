FROM python:3.12-alpine

ENV PYTHONUNBUFFERED=1 \
    CHROME_BIN=/usr/bin/chromium-browser

WORKDIR /app

RUN apk add --no-cache \
      chromium chromium-chromedriver \
      nss freetype harfbuzz \
      ttf-freefont ttf-dejavu \
      tzdata

COPY noip-renew.py requirements.txt ./

RUN pip3 install --no-cache-dir -r ./requirements.txt

RUN mkdir -p ./screenshots

ENTRYPOINT ["python3", "noip-renew.py"]
