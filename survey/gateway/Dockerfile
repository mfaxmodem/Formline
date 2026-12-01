FROM docker.arvancloud.ir/library/python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Asia/Tehran

WORKDIR /srv
COPY gateway.py /srv/gateway.py

RUN useradd --system --uid 10001 --no-create-home gateway
USER 10001

EXPOSE 8080
CMD ["python", "/srv/gateway.py"]
