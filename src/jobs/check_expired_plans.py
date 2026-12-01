"""Reset expired membership plans to Free. Run from host cron:
docker exec dictation-studio-service python -m jobs.check_expired_plans
"""
import logging

from payments.routes import check_expired_plans

logging.basicConfig(level=logging.INFO)

if __name__ == '__main__':
    print(check_expired_plans())
