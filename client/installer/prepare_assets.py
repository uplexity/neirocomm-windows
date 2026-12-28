"""Refresh bundled Unbounded subsets from the platform checkout. Not needed for a normal build.
Run with fonttools 4.69.1 + brotli 1.2.1. No system font installation or network access.
"""
import base64
from pathlib import Path
import re
import shutil
import tempfile

from fontTools.merge import Merger
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.subset import Options, Subsetter
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

root = Path(__file__).resolve().parent
repo = root.parents[1]
family = repo/'node_modules/@fontsource-variable/unbounded'
assets = root/'assets'
assets.mkdir(exist_ok=True)
shutil.copyfile(family/'LICENSE',assets/'OFL.txt')

def instance(charset, weight):
    var = family/'files'/f'unbounded-{charset}-wght-normal.woff2'
    font = TTFont(var, recalcTimestamp=False)
    font.flavor = None
    return instantiateVariableFont(font,{'wght':weight},inplace=True)

# Only the Cyrillic and Latin characters used by the UI and version labels.
chars = set(range(32,127)) | set(range(0x410,0x450)) | set(map(ord,'Ёё№«»—–…•·„“”‘’€₽‑ '))
for weight, file, name in [(400,'body','Unbounded'),(500,'heading','Unbounded Medium')]:
    with tempfile.TemporaryDirectory() as temp:
        paths = []
        remaining = chars.copy()
        for group in ('latin','cyrillic'):
            font = instance(group,weight)
            available = remaining.intersection(font.getBestCmap())
            remaining.difference_update(available)
            options = Options()
            options.hinting = False
            sub = Subsetter(options=options)
            sub.populate(unicodes=available)
            sub.subset(font)
            target = str(Path(temp)/(group+'.ttf'))
            font.save(target)
            paths.append(target)
        merged = Merger().merge(paths)
        merged.recalcTimestamp = False
        merged['head'].modified = merged['head'].created
        merged['OS/2'].usWeightClass = weight
        for key,text in {1:name,2:'Regular',4:name,6:name.replace(' ',''),16:name,17:'Regular'}.items():
            merged['name'].removeNames(nameID=key)
            merged['name'].setName(text,key,3,1,0x409)
        if 'STAT' in merged: del merged['STAT']
        merged.save(assets/(file+'.ttf'))

# Reproduce the cabinet wordmark in outlines: Unbounded 700, 19px, tracking -1px.
font = instance('latin',700)
glyphs = font.getGlyphSet()
scale = 19/font['head'].unitsPerEm
pen = SVGPathPen(glyphs,ntos=lambda x:f'{x:.3f}'.rstrip('0').rstrip('.'))
x = 0
for letter in 'neirocomm':
    g = glyphs[font.getBestCmap()[ord(letter)]]
    g.draw(TransformPen(pen,(scale,0,0,-scale,x,18)))
    x += g.width*scale - 1
(assets/'wordmark.path').write_text(pen.getCommands(),encoding='ascii')
# The web logo uses the same alpha mask in both themes.
svg = (repo/'src/assets/logo-black.svg').read_text(encoding='utf8')
payload = re.search(r'data:image/png;base64,([^"]+)',svg)[1]
(assets/'logo-black.png').write_bytes(base64.b64decode(payload,validate=True))
print('Wordmark width',round(x,2), 'px')
