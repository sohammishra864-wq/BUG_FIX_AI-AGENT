FROM python:3.15-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# The agent writes its session database under /app, so the user must own it.
RUN useradd --create-home app && chown -R app /app
USER app
ENV PORT=8080
ENV PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python", "main.py"]
