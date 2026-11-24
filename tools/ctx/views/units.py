"""Presentation only: binary KB / MB, three significant digits, exact title."""
import html
import re


def human(value):
    n = abs(value)
    unit, scale = ('MB', 1024**2) if n >= 1024**2 else ('KB', 1024) if n >= 1024 else ('B', 1)
    return '%s %s' % (format(float(format(value/scale, '.3g')), 'f').rstrip('0').rstrip('.') if value else '0', unit)


def size(value):
    return '<span title="%d bytes">%s</span>' % (value, human(value))


def prose(text, escape=True):
    """Convert literal prose byte quantities; leave expressions/source code intact."""
    def replace(match):
        value=float(match[1].replace(',',''))*{'B':1,'bytes':1,'KB':1024,'MB':1024**2,'KiB':1024,'MiB':1024**2}[match[2]]
        return size(int(value))
    return re.sub(r'(?<![\w.])(-?[\d,]+(?:\.\d+)?)\s*(bytes|KiB|MiB|KB|MB|B)\b', replace, html.escape(text) if escape else text)


def markdown_sizes(text):
    """Keep source fences literal; size-bearing inline code supports real titles."""
    chunks=re.split(r'(```[^\n]*\n.*?```)',text,flags=re.S)
    for i in range(0,len(chunks),2):
        parts=re.split(r'(`[^`\n]+`)',chunks[i])
        for j,part in enumerate(parts):
            if j%2:
                if re.search(r'\d\s*(?:bytes|KiB|MiB|KB|MB|B)\b',part):
                    parts[j]='<code>'+prose(part[1:-1])+'</code>'
            else: parts[j]=prose(part,escape=False)
        chunks[i]=''.join(parts)
    return ''.join(chunks)
