"""Cell-level PRB statistics; active optimization cells only, never sum RRUs."""
def summarize_prb(values):
    values = sorted(values)
    n = len(values)
    if not n:
        return dict(active_cells=0, mean_raw_percent=None, max_raw_percent=None,
                    p95_raw_percent=None, over_100_cells=0, over_100_fraction=None)
    position = .95 * (n - 1)
    lower = int(position)
    p95 = values[lower] + (position - lower) * (values[min(lower+1, n-1)] - values[lower])
    over = sum(v > 100 for v in values)
    return dict(active_cells=n, mean_raw_percent=sum(values)/n, max_raw_percent=values[-1],
                p95_raw_percent=p95, over_100_cells=over, over_100_fraction=over/n)


def flow_prb_metrics(data):
    return [summarize_prb([data['cell_prb_slope'][i]*flow['traffic'][i]+data['cell_prb_intercept'][i]
                         for i,h in enumerate(data['cell_hardware']) if h>=0 and flow['active'][i]])
            for flow in data['flows']]
