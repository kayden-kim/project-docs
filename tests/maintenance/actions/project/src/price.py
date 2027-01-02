def charge(total, discount):
    """Return what the customer pays."""
    return max(0, total - discount)
