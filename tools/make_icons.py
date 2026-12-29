"""Gera assets/icons/{app,server,updater}.{ico,png}. Precisa só de Pillow."""
import os
from PIL import Image, ImageDraw

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "icons")
S, WHITE, AMBER = 1024, (255, 255, 255, 255), (255, 184, 64, 255)


def base(top, bottom):
    grad = Image.new("RGBA", (S, S))
    d = ImageDraw.Draw(grad)
    for y in range(S):
        t = y / (S - 1)
        d.line([(0, y), (S, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)) + (255,))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([32, 32, S - 32, S - 32], 220, fill=255)
    out = Image.new("RGBA", (S, S))
    out.paste(grad, (0, 0), mask)
    return out


def app_icon():
    """Capinha vista por trás, com o recorte da câmera."""
    im = base((64, 140, 255), (28, 60, 170))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([282, 142, 742, 882], 110, outline=WHITE, width=56)
    d.rounded_rectangle([370, 230, 570, 430], 56, fill=AMBER)
    for y in (286, 374):
        d.ellipse([420, y - 34, 488, y + 34], fill=(28, 60, 170, 255))
    return im


def server_icon():
    """Três nós ligados a um centro (a rede)."""
    im = base((45, 62, 84), (16, 24, 38))
    d = ImageDraw.Draw(im)
    center, nodes = (512, 540), [(512, 220), (232, 752), (792, 752)]
    for n in nodes:
        d.line([center, n], fill=WHITE, width=52)
    for x, y in nodes:
        d.ellipse([x - 104, y - 104, x + 104, y + 104], fill=(64, 200, 170, 255))
    d.ellipse([382, 410, 642, 670], fill=AMBER)
    return im


def updater_icon():
    """Seta para baixo sobre uma bandeja (instalar/atualizar)."""
    im = base((46, 180, 110), (14, 105, 70))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([452, 170, 572, 560], 40, fill=WHITE)
    d.polygon([(272, 470), (752, 470), (512, 720)], fill=WHITE)
    d.rounded_rectangle([232, 770, 792, 862], 46, fill=AMBER)
    return im


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    for name, image in (("app", app_icon()), ("server", server_icon()), ("updater", updater_icon())):
        image.resize((256, 256), Image.LANCZOS).save(os.path.join(OUT, name + ".png"))
        image.save(os.path.join(OUT, name + ".ico"), sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
