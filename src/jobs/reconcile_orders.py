"""Grant paid orders whose webhook was lost, refresh subscriptions, and reward inviters whose friends' refund period is
over. Run from host cron:
docker exec dictation-studio-service python -m jobs.reconcile_orders
"""
import logging

from payments import waffo_service

logging.basicConfig(level=logging.INFO)

if __name__ == '__main__':
    print(waffo_service.reconcile_pending_orders())
