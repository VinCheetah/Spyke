def max_show(strings: list[str], max_show: int = 5, sep: str = ", ") -> str:
    """Tronque une liste de chaînes pour l'affichage compact."""
    display = sep.join(strings[:max_show])
    if len(strings) > max_show:
        display += f"... (+{len(strings) - max_show})"
    return display
