import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from sniper.bot import main

Path("logs").mkdir(exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    handlers=[
        RotatingFileHandler("logs/sniper.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
if __name__ == "__main__":
    main()
