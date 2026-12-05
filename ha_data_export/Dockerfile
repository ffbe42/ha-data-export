FROM ghcr.io/home-assistant/base-python:3.14-alpine3.24

RUN apk add --no-cache tzdata
RUN pip install --no-cache-dir "aiohttp==3.14.5" "paho-mqtt==2.2.0"

COPY ha-data-export.py /ha-data-export.py
COPY ha-data-export-run.sh /ha-data-export-run.sh
RUN chmod a+x /ha-data-export-run.sh

CMD ["/ha-data-export-run.sh"]
