from PIL import Image, ImageDraw
im = Image.new("RGBA", (256, 256))
d = ImageDraw.Draw(im)
d.ellipse((8, 8, 248, 248), fill="#2f6fed")
d.rectangle((108, 55, 148, 140), fill="white")
d.polygon([(70, 125), (186, 125), (128, 190)], fill="white")
d.rectangle((70, 200, 186, 215), fill="white")
im.save("icon.ico")
