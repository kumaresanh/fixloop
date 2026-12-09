from PIL import Image, ImageDraw


def thumbnail(img, max_side=128):
    w, h = img.size
    scale = max_side / max(w, h)
    return img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.ANTIALIAS)


def label_width(text):
    canvas = Image.new("RGB", (400, 50))
    draw = ImageDraw.Draw(canvas)
    w, _h = draw.textsize(text)
    return w
