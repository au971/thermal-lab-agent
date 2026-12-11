"""Parse and format elapsed-time strings."""

def parse_elapsed_sec(val: str) -> float:

    if not val:
        return 0.0
    try:
        return float(val)
    except ValueError:
        pass
    m, s = 0.0, 0.0
    val_str = str(val).lower()
    if 'm' in val_str:
        parts = val_str.split('m')
        m = float(parts[0].strip() or 0)
        if 's' in parts[1]:
            s = float(parts[1].replace('s', '').strip() or 0)
    elif 's' in val_str:
        s = float(val_str.replace('s', '').strip() or 0)
    return m * 60.0 + s

def format_elapsed_str(seconds: float, interval: float = 0) -> str:

    total_sec = max(0, int(round(seconds)))
    if total_sec == 0 and interval > 0 and interval % 60 == 0:
        return "0 m"
    m, s = divmod(total_sec, 60)
    if m > 0 and s > 0:
        return f"{m} m {s} s"
    elif m > 0:
        return f"{m} m"
    else:
        return f"{s} s"