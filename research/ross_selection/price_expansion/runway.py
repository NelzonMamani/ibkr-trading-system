"""Integer, cost-aware price runway research. No orders or future prices.

All prices are integer cents; money is integer hundredths of a cent.
The supplied models are scenario assumptions, not broker fee quotations.
An observed historical rail is context, not a prediction or fill.
"""
from dataclasses import dataclass
from typing import Callable

@dataclass(frozen=True)
class Runway:
    shares:int
    paid:int
    stop_bid:int
    loss_at_stop:int
    breakeven_bid:int
    minimum_profit_bid:int
    target_bid:int
    target_net:int
    estimated_entry_cash:int

def break_even_bid(shares:int,paid:int,extra:int,min_net:int,
                   net:Callable[[int,int,int],int],adverse:Callable[[int,int],int])->int:
    """First integer bid with hypothetical immediate net >= min_net.
    The net and slippage models must be monotone in gross exit bid.
    Uses no quote after decision. An eventual order still requires fresh depth,
    price, timing and actual execution evidence.
    """
    if type(shares) is not int or type(paid) is not int or shares<=0 or paid<=0 or extra<0 or min_net<0:
        raise ValueError('invalid assumed cost input')
    def payoff(b):return net(shares,paid,max(1,b-adverse(b,extra)))
    lo,hi=1,max(2,paid)
    while payoff(hi)<min_net:
        hi*=2
        if hi>100_000_000:raise ValueError('cost model has no finite bounded hurdle')
    while lo<hi:
        mid=(lo+hi)//2
        if payoff(mid)>=min_net:hi=mid
        else:lo=mid+1
    return lo

def assess(shares,cap,stop_bid,bid,extra,net,adverse,fee):
    if not 0<stop_bid<bid<cap or shares<=0:raise ValueError('invalid long plan')
    return assess_at_paid(shares,cap+adverse(cap,extra),stop_bid,bid,extra,net,adverse,fee)

def assess_at_paid(shares,paid,stop_bid,bid,extra,net,adverse,fee):
    """Evaluate a specified all-in hypothetical entry bound. For a strict
    fill route which rejects all paid > limit, paid=limit is the upper bound.
    Do not use that bound for routes allowing modeled cost above the limit.
    """
    if not 0<stop_bid<bid<paid or shares<=0:raise ValueError('invalid long plan')
    loss=max(0,-net(shares,paid,max(1,stop_bid-adverse(stop_bid,extra))))
    target=paid+2*(paid-stop_bid)
    return Runway(shares,paid,stop_bid,loss,
        break_even_bid(shares,paid,extra,0,net,adverse),
        break_even_bid(shares,paid,extra,1,net,adverse),
        target,net(shares,paid,max(1,target-adverse(target,extra))),
        100*shares*paid+fee(shares,paid))

def observed_ceiling_return(plan,ceiling_bid,extra,net,adverse):
    if ceiling_bid is None:return None
    if type(ceiling_bid) is not int or ceiling_bid<=0:raise ValueError('invalid historical ceiling')
    return net(plan.shares,plan.paid,max(1,ceiling_bid-adverse(ceiling_bid,extra)))

def criteria(plan,ceiling_bid,extra,net,adverse,required_reward_ratio=0):
    """Historical sufficient price room at risk-adjusted costs, not a buy signal."""
    payoff=observed_ceiling_return(plan,ceiling_bid,extra,net,adverse)
    return payoff is not None and payoff>0 and payoff>=required_reward_ratio*plan.loss_at_stop
