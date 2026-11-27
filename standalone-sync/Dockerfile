FROM python:3.13-slim
WORKDIR /app
COPY server.py .
ENV OC_BIND=0.0.0.0 PORT=8080
USER 65534:65534
EXPOSE 8080
CMD ["python", "-u", "server.py"]
