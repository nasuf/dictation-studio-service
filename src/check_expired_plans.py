"""Reset expired membership plans to Free. Run from host cron:
docker exec dictation-studio-service python check_expired_plans.py
"""
import logging

from payment import check_expired_plans

logging.basicConfig(level=logging.INFO)

if __name__ == '__main__':
    print(check_expired_plans())
