"""Create a deterministic synthetic image and run the project's converter.

Run from the repository root: python docs/generate_demo.py
The PNG is an original mathematical landscape, not a photograph or AI image.
The SVG shows the actual default converter cells when this script is run.
"""
import math
import sys
from pathlib import Path
from html import escape
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from converter import convert_image_to_cells

WIDTH, HEIGHT = 72, 24
COLORS = [(16,25,36),(27,45,57),(37,66,76),(52,100,107),
          (84,151,147),(155,185,171),(225,157,78),(247,192,104)]

def pixel(x, y):
    ridge1 = 12 + math.floor(3*math.sin(x*.17)+1.5*math.sin(x*.39)+.5)
    ridge2 = 16 + math.floor(2*math.sin(x*.13+1)+math.sin(x*.32)+.5)
    sun = ((x-47)/11)**2 + ((y-8)/5.5)**2 <= 1
    if y >= 19:
        reflection = abs(x-47) < (y-18)*2+3
        return COLORS[6 if reflection and (x+3*y)%7<3 else
                      (3 if (x+2*y)%11<3 else 2)]
    if y >= ridge2: return COLORS[3]
    if y >= ridge1: return COLORS[2]
    if sun: return COLORS[7 if y<8 else 6]
    if (x*29+y*47)%173 == 0: return COLORS[5]
    return COLORS[1 if y>=9 else 0]

def main():
    image = Image.new("RGB", (WIDTH, HEIGHT))
    image.putdata([pixel(x,y) for y in range(HEIGHT) for x in range(WIDTH)])
    dest = ROOT / "docs" / "assets"
    dest.mkdir(parents=True, exist_ok=True)
    image.save(dest / "procedural-source.png")
    # A 1:1 source-to-cell grid keeps the comparison exact; the SVG stretches
    # both panels identically to match a typical rectangular character cell.
    cells = convert_image_to_cells(image, output_width=WIDTH, char_aspect_ratio=1.0)
    svg = ['<svg xmlns="http://www.w3.org/2000/svg" width="960" height="376" viewBox="0 0 960 376">',
           '<rect width="960" height="376" rx="10" fill="#10151a"/>',
           '<path d="M0 39H960" stroke="#35424a"/>',
           '<g font-family="monospace" font-size="12" fill="#cdd8dd">',
           '<text x="480" y="24" text-anchor="middle">ascii-wallpaper / procedural demo</text>',
           '<text x="24" y="68">01 / SOURCE</text><text x="504" y="68">02 / GLYPH GRID</text>',
           '<text x="480" y="208" text-anchor="middle">→</text>',
           '<text x="24" y="352">72 × 24 cells</text>',
           '<text x="936" y="352" text-anchor="end">Rec. 601 luma / default charset / RGB</text></g>',
           '<rect x="504" y="86" width="432" height="240" fill="#080e14"/>']
    for y,row in enumerate(cells):
        for x,cell in enumerate(row):
            r,g,b = image.getpixel((x,y))
            svg.append(f'<rect x="{24+x*6}" y="{86+y*10}" width="6" height="10" fill="rgb({r},{g},{b})"/>')
            if cell.character != " ":
                svg.append(f'<text x="{504+x*6}" y="{94+y*10}" font-family="monospace" font-size="10" fill="rgb({cell.red},{cell.green},{cell.blue})">{escape(cell.character)}</text>')
    svg.append("</svg>")
    (dest / "procedural-demo.svg").write_text("\n".join(svg), encoding="utf-8")
    print("Created docs/assets/procedural-source.png and procedural-demo.svg")

if __name__ == "__main__":
    main()
