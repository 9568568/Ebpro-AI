"""Original, text-free industrial faces with matched hardware and status optics."""
from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer


def _equipment(kind):
    bolt = lambda x,y: f'<circle cx="{x}" cy="{y}" r="1.5" fill="#94afc2"/><path d="M{x-1} {y}h2" stroke="#203040" stroke-width=".6"/>'
    if kind == 'pump':
        body = '''<path d="M12 80h73v6H12zm10-6 5-15h38l9 15z"/>
          <path d="M51 30V12h29v13H65v13zM6 40h21v16H6z"/>
          <rect x="5" y="37" width="7" height="22" rx="1"/><rect x="72" y="9" width="10" height="20" rx="1"/>
          <circle cx="47" cy="49" r="27"/><circle cx="47" cy="49" r="21" fill="#122536"/>
          <circle cx="47" cy="49" r="16" fill="url(#steel)"/>
          <g fill="#203b4d" stroke="#89aabd" stroke-width=".7">'''
        body += ''.join(f'<path d="M47 46q-13-13-14 0 5 11 14 7z" transform="rotate({a} 47 49)"/>' for a in (0,120,240))
        body += '</g><circle cx="47" cy="49" r="5" fill="#b0c5d1"/>'
        body += ''.join(bolt(x,y) for x,y in ((28,33),(67,33),(28,65),(67,65),(8,40),(8,56),(76,13),(76,25)))
        return body
    if kind == 'valve':
        return '''<path d="M8 48h18l22 12 22-12h18v24H70L48 60 26 72H8z"/>
          <rect x="8" y="43" width="7" height="34" rx="2"/><rect x="81" y="43" width="7" height="34" rx="2"/>
          <path d="M43 25h10v30H43z"/><rect x="22" y="10" width="52" height="24" rx="5"/>
          <rect x="26" y="14" width="44" height="13" rx="2" fill="#1d3445"/>
          <path d="M31 17v7m6-7v7m6-7v7m6-7v7m6-7v7" stroke="#62879d"/>
          <circle cx="48" cy="60" r="10" fill="#203849"/><path d="M41 60h14M48 53v14" stroke="#a8c3d3"/>
          <path d="M11 48v24m73-24v24" stroke="#afc5d0"/>''' + bolt(26,30) + bolt(70,30)
    if kind == 'tank':
        return '''<path d="M24 23q0-14 24-14t24 14v47q0 9-11 13v7h-6v-5H41v5h-6v-7q-11-4-11-13z"/>
          <ellipse cx="48" cy="23" rx="24" ry="8" fill="url(#steel)"/>
          <path d="M25 70q23 12 46 0M33 30v39" stroke="#a9c2d1" fill="none"/>
          <rect x="40" y="32" width="17" height="39" rx="4" fill="#0c1d2c" stroke="#7294a8"/>
          <rect x="43" y="47" width="11" height="21" rx="2" fill="url(#water)" stroke="none"/>
          <path d="M58 40h5m-5 8h5m-5 8h5m-5 8h5M44 7h8v8h-8" stroke="#a8c4d3"/>
          <path d="M71 66h15v9H71zM26 46H13v8h13z"/>'''
    if kind == 'fan':
        body = '''<rect x="10" y="10" width="76" height="76" rx="8"/>
          <circle cx="48" cy="48" r="33" fill="#0c1b28"/>
          <g fill="url(#steel)" stroke="#66889e" stroke-width=".8">'''
        body += ''.join(f'<path d="M45 44Q23 17 48 18q15 6 5 26z" transform="rotate({a} 48 48)"/>' for a in (0,90,180,270))
        body += '</g><g fill="none" stroke="#8daabc" stroke-opacity=".5" stroke-width=".7">'
        body += ''.join(f'<circle cx="48" cy="48" r="{r}"/>' for r in (17,23,29,33))
        body += ''.join(f'<path d="M15 48h66" transform="rotate({a} 48 48)"/>' for a in (0,45,90,135))
        return body + '</g><circle cx="48" cy="48" r="7" fill="#acc4d2"/>' + ''.join(bolt(x,y) for x,y in ((16,16),(80,16),(16,80),(80,80)))
    if kind == 'motor':
        return '''<path d="M13 79h69v6H13zm10-12h9v12h-9zm34 0h9v12h-9zm18-30h17v12H75z"/>
          <rect x="12" y="27" width="65" height="43" rx="10"/><ellipse cx="20" cy="48" rx="9" ry="19"/>
          <rect x="32" y="14" width="30" height="14" rx="3"/>
          <path d="M34 30v36m7-36v36m7-36v36m7-36v36m7-36v36m7-36v36" stroke="#a0bdcc" stroke-width="2"/>
          <path d="M35 33v30m7-30v30m7-30v30m7-30v30m7-30v30m7-30v30" stroke="#254050" stroke-width="1.5"/>
          <path d="M17 35v25m4-28v30M77 39h14" stroke="#aac6d4"/>
          <rect x="37" y="18" width="20" height="6" rx="1" fill="#1a3040"/>''' + bolt(17,30) + bolt(17,65)
    raise ValueError('设备图元类型无效。')


def render_face(kind, width, height, on, palette):
    red, amber, green = '#F26B71', '#EAB65D', '#38C998'
    hue = red if kind in {'lamp-red','pilot-btn-red','estop-btn','stop-outline'} else amber if kind == 'lamp-amber' else green
    lens = hue if on else '#526878'
    defs = f'''<defs>
      <linearGradient id="steel" x1="0" y1="0" x2=".85" y2="1"><stop stop-color="#a3bfce"/><stop offset=".16" stop-color="#58788e"/><stop offset=".48" stop-color="#2c485c"/><stop offset=".82" stop-color="#45687e"/><stop offset="1" stop-color="#203747"/></linearGradient>
      <linearGradient id="water" x2="0" y2="1"><stop stop-color="#65d8e1" stop-opacity=".9"/><stop offset="1" stop-color="#217d9c"/></linearGradient>
      <linearGradient id="face" x2="0" y2="1"><stop stop-color="#24384a"/><stop offset="1" stop-color="#101e2c"/></linearGradient>
      <linearGradient id="cap" x2="0" y2="1"><stop stop-color="{'#9f3442' if on else '#f5757b'}"/><stop offset=".48" stop-color="{'#822232' if on else '#d93a4c'}"/><stop offset="1" stop-color="#691e2e"/></linearGradient>
      <radialGradient id="lens" cx=".35" cy=".28" r=".76"><stop stop-color="{'#c7ffe7' if on else '#9aabb6'}"/><stop offset=".24" stop-color="{lens}"/><stop offset="1" stop-color="{'#124d41' if on else '#243949'}"/></radialGradient>
      <radialGradient id="glow"><stop stop-color="{hue}" stop-opacity=".27"/><stop offset="1" stop-color="{hue}" stop-opacity="0"/></radialGradient>
    </defs>'''
    vw, vh = width, height
    if kind in {'pump','valve','tank','fan','motor'}:
        vw = vh = 96
        body = '<ellipse cx="48" cy="89" rx="38" ry="3" fill="#000" opacity=".22"/>'
        body += f'<g fill="url(#steel)" stroke="#7594a8" stroke-width="1" stroke-linejoin="round">{_equipment(kind)}</g>'
        body += f'<circle cx="81" cy="81" r="9" fill="url(#glow)"/><circle cx="81" cy="81" r="5" fill="#0c1a25" stroke="#476477"/><circle cx="81" cy="81" r="3" fill="url(#lens)"/>'
    elif kind in {'indicator','status','lamp-red','lamp-amber','ring-lamp','pilot-btn-green','pilot-btn-red','estop-btn'}:
        vw = vh = 96
        body = ''
        if kind.startswith('pilot'):
            body += '<rect x="5" y="5" width="86" height="86" rx="12" fill="url(#face)" stroke="#3a5266"/><rect x="7" y="7" width="82" height="82" rx="10" fill="none" stroke="#fff" stroke-opacity=".06"/>'
        if kind == 'estop-btn':
            body += '<circle cx="48" cy="48" r="44" fill="#e8b94f" stroke="#8b6b32" stroke-width="2"/>'
            body += ''.join(f'<path d="M42 6h10l-5 9H37z" fill="#202a32" transform="rotate({a} 48 48)"/>' for a in range(0,360,30))
        elif on:
            body += '<circle cx="48" cy="48" r="43" fill="url(#glow)"/>'
        body += '<circle cx="48" cy="49" r="32" fill="#0b1722" stroke="#526d80" stroke-width="1.4"/><circle cx="48" cy="48" r="29" fill="url(#steel)"/><circle cx="48" cy="48" r="26" fill="#0b1825"/>'
        if kind == 'ring-lamp':
            body += f'<circle cx="48" cy="48" r="21" fill="url(#face)" stroke="{palette.clock if on else "#4c6375"}" stroke-width="4"/><circle cx="48" cy="48" r="16" fill="none" stroke="#688396" stroke-opacity=".2"/>'
        else:
            body += f'<circle cx="48" cy="{50 if on and kind=="estop-btn" else 48}" r="24" fill="url(#{"cap" if kind=="estop-btn" else "lens"})" stroke="#fff" stroke-opacity=".12"/>'
            body += '<path d="M30 40q5-14 20-13" fill="none" stroke="#fff" stroke-opacity=".25" stroke-width="1.8" stroke-linecap="round"/>'
    elif kind == 'checkbox':
        vw = vh = 32
        body = f'<rect x="3" y="3" width="26" height="26" rx="5" fill="{palette.clock if on else palette.header}" stroke="{palette.edge}"/><rect x="4.5" y="4.5" width="23" height="23" rx="4" fill="none" stroke="#fff" stroke-opacity=".09"/>'
        if on:
            body += '<path d="m9 16 5 5 10-11" stroke="#062033" fill="none" stroke-width="2.5" stroke-linecap="round"/>'
    elif kind in {'toggle-switch','pill-status'}:
        body = f'<rect x="1" y="1" width="{width-2}" height="{height-2}" rx="{height/2}" fill="{palette.clock if on and kind=="toggle-switch" else palette.header}" stroke="{palette.edge}"/><rect x="2" y="2" width="{width-4}" height="{height-4}" rx="{height/2-1}" fill="none" stroke="#fff" stroke-opacity=".08"/>'
        x = width-height/2 if on and kind=='toggle-switch' else height/2
        r = height*(.34 if kind=='toggle-switch' else .12)
        body += f'<circle cx="{x}" cy="{height/2+1}" r="{r+1}" fill="#000" opacity=".24"/><circle cx="{x}" cy="{height/2}" r="{r}" fill="{("#edf6fa" if on else "#8da6b8") if kind=="toggle-switch" else lens}"/>'
    else:
        fill, edge = {'primary-btn':(palette.clock,palette.clock),'secondary-btn':(palette.header,palette.edge),'reset':(palette.header,palette.clock),'stop-outline':(palette.header,red)}[kind]
        body = f'<rect x=".5" y=".5" width="{width-1}" height="{height-1}" rx="6" fill="{fill}" stroke="{edge}"/><rect x="2" y="2" width="{width-4}" height="{height-4}" rx="4" fill="none" stroke="#fff" stroke-opacity=".08"/>'
        if on:
            body += f'<rect x="1" y="1" width="{width-2}" height="{height-2}" rx="6" fill="#000" opacity=".22"/>'
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {vw} {vh}">{defs}{body}</svg>'
    image = QImage(width*2, height*2, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        QSvgRenderer(QByteArray(svg.encode())).render(painter, QRectF(0,0,width*2,height*2))
    return image.scaled(width,height,Qt.AspectRatioMode.IgnoreAspectRatio,Qt.TransformationMode.SmoothTransformation)
