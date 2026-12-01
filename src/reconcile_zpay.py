"""Grant paid ZPAY orders whose callback was lost. Run from host cron:
docker exec dictation-studio-service python reconcile_zpay.py
"""
import logging

from payment_zpay import reconcile_pending_zpay_orders

logging.basicConfig(level=logging.INFO)

if __name__ == '__main__':
    print(reconcile_pending_zpay_orders())
