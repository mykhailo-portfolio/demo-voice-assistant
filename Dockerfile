# The voice demo: the server, the page and a headless Chromium for the CRM.
# The base image carries the browsers of exactly this Playwright version: keep the
# tag in step with requirements.txt.
FROM mcr.microsoft.com/playwright/python:v1.49.1-noble

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app app
COPY web web
COPY scripts scripts

# session journals and the use of access codes: volumes in deploy/docker-compose.yml
RUN mkdir logs data && chown pwuser:pwuser logs data
USER pwuser
ENV PYTHONUNBUFFERED=1

EXPOSE 8000
ENTRYPOINT ["python", "scripts/serve.py", "--host", "0.0.0.0", "--port", "8000"]
CMD ["--public"]
