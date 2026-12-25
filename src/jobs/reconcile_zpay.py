"""Grant paid ZPAY and Waffo orders whose callback was lost. Run from host cron:
docker exec dictation-studio-service python -m jobs.reconcile_zpay
"""
import logging

from payments import waffo_service
from payments.zpay_service import reconcile_pending_zpay_orders

logging.basicConfig(level=logging.INFO)

if __name__ == '__main__':
    print(reconcile_pending_zpay_orders())
    print('waffo', waffo_service.reconcile_pending_orders())
