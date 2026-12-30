FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1
# Fixed stake per trade. A STAKE variable in Railway overrides this.
ENV STAKE=0.35
# Markets to trade. A SYMBOLS variable in Railway overrides this.
ENV SYMBOLS=cryBTCUSD
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py differs.py ./
# Change to "bot.py" to go back to the Bitcoin multiplier bot.
CMD ["python", "differs.py"]
