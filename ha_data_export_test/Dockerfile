FROM ghcr.io/home-assistant/base-python:3.14-alpine3.24

RUN pip install --no-cache-dir "aiohttp>=3.9,<4" "paho-mqtt>=2.0,<3"

COPY ha-data-export-test.py /ha-data-export-test.py
COPY ha-data-export-test-run.sh /ha-data-export-test-run.sh
RUN chmod a+x /ha-data-export-test-run.sh

CMD ["/ha-data-export-test-run.sh"]
