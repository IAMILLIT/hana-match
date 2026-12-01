FROM python:3.12-slim
WORKDIR /app
COPY server.py index.html ./
ENV PORT=8000 DB_PATH=/data/data.sqlite3
RUN mkdir -p /data
EXPOSE 8000
CMD ["python", "server.py"]
