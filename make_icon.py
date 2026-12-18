from PIL import Image, ImageDraw

S = 256
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
# rounded dark tile
d.rounded_rectangle([8, 8, S - 8, S - 8], radius=48, fill="#14171c")
# rocket (centered, tilted slightly? keep straight)
cx = S // 2
# fins
d.polygon([(cx - 42, 158), (cx - 86, 228), (cx - 42, 212)], fill="#e05c5c")
d.polygon([(cx + 42, 158), (cx + 86, 228), (cx + 42, 212)], fill="#e05c5c")
# body
d.rounded_rectangle([cx - 42, 68, cx + 42, 196], radius=18, fill="#e6ecf3")
# stripe
d.rectangle([cx - 42, 150, cx + 42, 168], fill="#e05c5c")
# nose
d.polygon([(cx, 18), (cx - 42, 72), (cx + 42, 72)], fill="#e05c5c")
# porthole
d.ellipse([cx - 24, 92, cx + 24, 140], fill="#2a323d")
d.ellipse([cx - 15, 101, cx + 15, 131], fill="#39c0a8")
# flame
d.polygon([(cx - 18, 200), (cx + 18, 200), (cx + 8, 228), (cx, 246), (cx - 8, 228)],
          fill="#ffc13b")
d.polygon([(cx - 8, 200), (cx + 8, 200), (cx, 222)], fill="#fff2b0")
img.save("rocket.ico", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
print("icon written")
