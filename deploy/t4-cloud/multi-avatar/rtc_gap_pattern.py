"""Registered conditions for the UDP hold experiment. No network imports."""

# Relative to the first path report. Intervals are deliberately synthetic.
# 250 ms of hold plus normal 20 ms frame spacing can produce a 270 ms gap.
PROFILES={
    'clean':(),
    'once':(3180,),
    'cluster':(3180,6980,7380,7780),
    'spaced':(3180,4880,6980,9480),
}
HOLD=250
# Pace the accumulated datagrams after the hold instead of dumping a large
# batch into a local socket. These are byte budgets, not measured bandwidth.
DRAIN=6_000_000  # 48 Mbit/s
BURST=24_000
LIMIT=2_000_000
