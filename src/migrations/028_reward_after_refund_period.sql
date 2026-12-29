-- An inviter's reward waits until the friend's payment can no longer be refunded. Set when it was refunded before
-- that: no reward is due then.

alter table billing.referrals add column refunded_at timestamptz;
