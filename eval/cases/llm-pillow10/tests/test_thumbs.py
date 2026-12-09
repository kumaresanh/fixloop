from PIL import Image

from thumbs import label_width, thumbnail


def test_thumbnail_keeps_aspect():
    t = thumbnail(Image.new("RGB", (1000, 500), "red"))
    assert t.size == (128, 64)


def test_thumbnail_is_smooth():
    img = Image.new("L", (200, 200), 0)
    img.paste(255, (0, 0, 100, 200))
    t = thumbnail(img, 20)
    # a resampling filter blends the edge; nearest-neighbour would not
    assert 0 < t.getpixel((10, 10)) < 255 or 0 < t.getpixel((9, 10)) < 255


def test_label_width_grows():
    assert 0 < label_width("a") < label_width("aaaa")
