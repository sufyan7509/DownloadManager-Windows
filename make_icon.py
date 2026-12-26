from PIL import Image, ImageDraw
S = 1024
grad = Image.new("RGB", (S, S))
g = ImageDraw.Draw(grad)
a, b = (124, 92, 255), (33, 212, 163)
for y in range(S):
    g.line((0, y, S, y), fill=tuple(int(a[k] + (b[k] - a[k]) * y / S) for k in range(3)))
mask = Image.new("L", (S, S))
ImageDraw.Draw(mask).rounded_rectangle((32, 32, S - 32, S - 32), 230, fill=255)
im = Image.new("RGBA", (S, S))
im.paste(grad, (0, 0), mask)
d = ImageDraw.Draw(im)
d.line((512, 210, 512, 600), fill="white", width=110)
d.line((330, 450, 512, 630, 694, 450), fill="white", width=110, joint="curve")
for x, y in ((512, 210), (330, 450), (694, 450)):
    d.ellipse((x - 55, y - 55, x + 55, y + 55), fill="white")
d.rounded_rectangle((250, 730, 774, 820), 45, fill="white")
im = im.resize((256, 256), Image.LANCZOS)
im.save("icon.ico")
im.save("logo.png")
im.resize((128, 128), Image.LANCZOS).save("icon128.png")
