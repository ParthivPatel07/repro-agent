FROM python:3.12-slim
WORKDIR /app
COPY target_app/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY target_app/ ./target_app/
EXPOSE 8080
CMD ["uvicorn", "target_app.app:app", "--host", "0.0.0.0", "--port", "8080"]
