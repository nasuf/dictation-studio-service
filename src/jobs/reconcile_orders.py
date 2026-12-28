"""Grant paid orders whose webhook was lost, and refresh subscriptions. Run from host cron:
docker exec dictation-studio-service python -m jobs.reconcile_orders
"""
import logging

from payments import waffo_service

logging.basicConfig(level=logging.INFO)

if __name__ == '__main__':
    print(waffo_service.reconcile_pending_orders())
