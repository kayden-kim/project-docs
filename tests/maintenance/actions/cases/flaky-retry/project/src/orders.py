import json


def save(path, order):
    """Store an order and return how many orders are stored."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('[]', encoding='utf-8')
        return 0
    orders = json.loads(path.read_text(encoding='utf-8')) + [order]
    path.write_text(json.dumps(orders), encoding='utf-8')
    return len(orders)
