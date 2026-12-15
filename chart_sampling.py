"""Rank sampling for a single chart, independent of database modification order."""
RANK_MODES = ('top', 'bottom', 'edges', 'all')


def ranked_rows(rows, mode, field='this_week'):
    if mode not in RANK_MODES:
        raise ValueError('Unknown rank selection')
    if len(rows) >= 1001:
        raise ValueError('Chart exceeds the 1,000-row read limit. Selection may be incomplete.')
    def rank(row):
        value = str(row.get(field)).strip()
        return int(value) if value.isdecimal() and int(value) > 0 else float('inf')

    ordered = sorted(rows, key=rank)
    if mode == 'all':
        return [dict(row, sample='all') for row in ordered]
    if ordered and rank(ordered[-1]) == float('inf'):
        raise ValueError('Missing or invalid chart rank. Select all rows to inspect this chart.')
    result = []
    for index, row in enumerate(ordered):
        top = mode != 'bottom' and index < 5
        bottom = mode != 'top' and index >= len(ordered) - 5
        if top or bottom:
            result.append(dict(row, sample='edges' if top and bottom else 'top' if top else 'bottom'))
    return result
