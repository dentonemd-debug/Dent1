"""Cod QR ca SVG (fără dependențe în plus: folosește encoderul QR din reportlab)."""
from reportlab.graphics.barcode.qr import QrCodeWidget


def qr_svg(text, border=2, level="M"):
    w = QrCodeWidget(text, barLevel=level)
    w.qr.make()
    m = w.qr.modules
    n = len(m)
    size = n + 2 * border
    parts = []
    for r, row in enumerate(m):
        c = 0
        while c < n:
            if row[c]:
                start = c
                while c < n and row[c]:
                    c += 1
                parts.append(f"M{start + border} {r + border}h{c - start}v1h-{c - start}z")
            else:
                c += 1
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" shape-rendering="crispEdges">'
            f'<rect width="{size}" height="{size}" fill="#fff"/><path d="{"".join(parts)}" fill="#000"/></svg>')
