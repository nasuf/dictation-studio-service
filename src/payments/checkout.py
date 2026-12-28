"""The plans page: each plan with every way to pay it."""
from payments import methods, prices, referrals, subscriptions, waffo_service

# In the order they are offered
ORDER = ('subscription', 'card', 'alipay', 'wechat')


def plans_for(email) -> dict:
    """{plans: [{plan, duration, lifetime, options: [{method, currency, price, recurring?, regularPrice?, discount?,
    endsAt?, priceAfter?}]}], lifetime, test, subscriptions}. lifetime: a lifetime member, who is sold the AI pack.
    A plan that can't be paid at the moment has no options."""
    kind = prices.sold_to(email)
    offer = referrals.offer_for(email)
    lists = prices.price_lists()
    allowed = methods.open_ones() if waffo_service.available_to(email) else ()
    plans = {(p['plan'], p['duration']): {'plan': p['plan'], 'duration': p['duration'], 'lifetime': bool(p.get('lifetime')),
                                          'options': []}
             for p in prices.priced(kind, None, 'CNY', lists)}
    for method in ORDER:
        if method not in allowed:
            continue
        for product in prices.priced(kind, offer, waffo_service.PRICES[method], lists):
            option = {k: product[k] for k in ('price', 'recurring', 'regularPrice', 'discount', 'endsAt', 'priceAfter')
                      if k in product}
            plans[product['plan'], product['duration']]['options'].append(
                {'method': method, 'currency': waffo_service.CURRENCY[method], **option})
    return {'plans': list(plans.values()), 'lifetime': kind != 'membership',
            'test': waffo_service.is_test(), 'subscriptions': subscriptions.list_for(email)}
