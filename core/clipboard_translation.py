"""Strict record grammar derived from fingerprinted templates and verified encoders."""
from functools import lru_cache
import hashlib
import struct

_RECT = struct.Struct('<4i')
_CLASSES = {'CPartObject': b'\xff\xff\x01\x00\x0b\x00CPartObject',
            'CDrawObject': b'\xff\xff\x01\x00\x0b\x00CDrawObject'}
_KINDS = ('line','rectangle','ellipse','bit_switch','function_key','bit_lamp','numeric','text',
          'direct_window','indirect_window','moving_shape','multi_state_switch')

# Each signature is the fixed part of a Function Key record independently copied
# before and after moving it in EBPro 6.10.02.421s. Geometry, labels and the other
# already verified encoder fields are excluded. All remaining bits must match.
_FUNCTION_KEY_SIGNATURES = frozenset({
    'd66d8fe7ae986c79aa03571a4808562e059ac0f2913180b52878850153701e6b',
    'e3da3f186d44b1c78bedab5586d652562c2cd09fef6a25465c4050445ce092f5',
})


def _strings(data):
    result, cursor = [], 0
    while (pos := data.find(b'\xff\xfe\xff',cursor)) >= 0:
        if pos+4>len(data): break
        end = pos+4+data[pos+3]*2
        if end>len(data): break
        try:
            text = data[pos+4:end].decode('utf-16-le')
        except UnicodeError:
            cursor=pos+3
            continue
        if all(c.isprintable() or c in '\r\n' for c in text):
            result.append((pos,end))
            cursor=end
        else: cursor=pos+3
    return result


class _RecordOffsets:
    """Map fixed byte ranges and string starts, never the inside of a variable string."""
    __slots__ = ("spans",)

    def __init__(self):
        self.spans = []

    def get(self, offset, default=None):
        for left, right, delta in self.spans:
            if left <= offset < right:
                return offset + delta
        return default

    def __getitem__(self, offset):
        pos = self.get(offset)
        if pos is None:
            raise KeyError(offset)
        return pos


def _normalize(data,start,model):
    reference, strings = model['reference'],model['strings']
    normalized, offsets, ref_pos, pos = bytearray(),_RecordOffsets(),0,start
    for left,right in [*strings,(len(reference),len(reference))]:
        size=left-ref_pos
        if pos+size>len(data): raise ValueError
        normalized.extend(data[pos:pos+size])
        offsets.spans.append((ref_pos, left + int(left < len(reference)), pos - ref_pos))
        pos+=size
        if left==len(reference): break
        if data[pos:pos+3]!=b'\xff\xfe\xff' or pos+4>len(data): raise ValueError
        end=pos+4+2*data[pos+3]
        if end>len(data): raise ValueError
        text=data[pos+4:end].decode('utf-16-le')
        if any(not c.isprintable() and c not in '\r\n' for c in text): raise ValueError
        normalized.extend(reference[left:right])
        pos,ref_pos=end,right
    return bytes(normalized),offsets,pos


@lru_cache(maxsize=1)
def _models():
    from .ebpro_executor import BLOB_ENCODERS,TEMPLATE_DIR
    from .template_schema import load_template_schema, patch_schema_format
    from .template_vault import read_template_bytes
    models=[]
    profiles = [(kind, kind, TEMPLATE_DIR, False) for kind in _KINDS]
    profiles.extend((kind, kind+'_three', TEMPLATE_DIR/'variants', False) for kind in ('moving_shape','multi_state_switch'))
    profiles.append(('numeric', 'numeric', TEMPLATE_DIR, True))
    for kind, template, root, read_only in profiles:
        schema=load_template_schema(template,root=root)
        entry=schema['formats'][0]
        try:
            raw = read_template_bytes(f"{template}_{entry['id']}.bin", root)
        except FileNotFoundError:
            continue
        if hashlib.sha256(raw).hexdigest() != entry['sha256'] or len(schema['formats']) != 1: continue
        cls='CDrawObject' if kind in ('line','rectangle','ellipse') else 'CPartObject'
        marker=_CLASSES[cls]
        declaration=raw.find(marker)
        if declaration!=103: continue
        start=declaration+len(marker)
        # 421s display records omit the input slots. Build their own fixed
        # signature with the calibrated encoder, never mask the missing bytes.
        sample = BLOB_ENCODERS[kind](raw, raw, {"blob_properties": {"input_enabled": False}}) if read_only else raw
        reference=sample[start:]
        model=dict(kind=kind,cls=cls,reference=reference,strings=_strings(reference),header=raw[40:101],record_start=start)
        rectangles=[tuple(g[k]-start for k in ('left','top','right','bottom'))
                    for g in entry['rect_groups'] if g['left']>=start]
        anchors=[tuple(g[k]-start for k in ('x','y')) for g in entry['anchor_groups']]
        if kind=='numeric':
            from .numeric_blob import TEXT_ANCHOR_OFFSET
            anchors.append((TEXT_ANCHOR_OFFSET-start,TEXT_ANCHOR_OFFSET+4-start))
        groups=[*rectangles,*anchors]
        if any(i<0 or i+4>len(reference) for g in groups for i in g): continue
        model.update(rectangles=rectangles,anchors=anchors)
        model['types']={reference[0]}
        mask=bytearray(len(reference))
        confirmed_strings=set()
        def confirm_strings(patched,offsets):
            for left,right in model['strings']:
                pos=offsets[left]
                size=4+2*patched[pos+3]
                if patched[pos:pos+size]!=reference[left:right]:
                    confirmed_strings.add(left)
        for g in groups:
            for offset in g: mask[offset:offset+4]=b'\xff'*4
        x,y,right,bottom=_RECT.unpack_from(raw,24)
        widget=dict(type=kind,x=x,y=y,width=right-x+1,height=bottom-y+1,blob_properties={})
        original = raw
        geometry = raw
        if template != kind:
            primary = load_template_schema(kind,root=TEMPLATE_DIR)['formats'][0]
            original = read_template_bytes(f"{kind}_{primary['id']}.bin", TEMPLATE_DIR)
            geometry = patch_schema_format(original, primary, x, y, right-x+1, bottom-y+1)
        def encode(candidate):
            if read_only:
                candidate = dict(candidate, blob_properties={**candidate['blob_properties'], 'input_enabled': False})
            if template != kind:
                candidate = dict(candidate, blob_properties={**candidate['blob_properties'], 'state_count': 3})
            return BLOB_ENCODERS[kind](original,geometry,candidate)
        # Only fields already implemented by the independently verified encoders
        # contribute mutable bits. Unknown extensions retain their full fingerprint.
        variants=[{}, {'font_color':'#000000'},{'font_color':'#FFFFFF'},
                  {'label_color':'#000000'},{'label_color':'#FFFFFF'},
                  {'label_color_state_1':'#000000'},{'label_color_state_1':'#FFFFFF'},
                  {'color':'#000000'},{'color':'#FFFFFF'},
                  {'interior_color':'#000000'},{'interior_color':'#FFFFFF'},
                  {'frame_color':'#000000'},{'frame_color':'#FFFFFF'},
                  {'fill_color':'#000000'},{'fill_color':'#FFFFFF'},
                  {'border_color':'#000000'},{'border_color':'#FFFFFF'},
                  {'line_color':'#000000'},{'line_color':'#FFFFFF'},
                  {'label_size':12},{'label_size':24},{'font_size':12},{'font_size':24},
                  {'label_font':'黑体'},{'font':'Arial'}, {'filled':True},{'filled':False},
                  {'border_width':8},{'line_width':8},{'line_style':'dash'},
                  {'draw_frame':True},{'draw_frame':False},{'draw_interior':True},{'draw_interior':False},
                  {'input_enabled':True},{'input_enabled':False},
                  {'label_state_1':'示例文字'},{'use_vector':False}]
        candidates=[dict(widget,blob_properties=p) for p in variants]
        if kind in ('direct_window','indirect_window'):
            candidates.append(dict(widget,blob_properties={'show_control_bar':True}))
        if kind=='direct_window':
            candidates.extend(dict(widget,blob_properties={'window_no':n,'trigger_state':'OFF'}) for n in (3,513,1999))
        if kind=='multi_state_switch':
            candidates.extend(dict(widget,mode='加',blob_properties=p) for p in (
                {'cycle':True}, {'sound_enabled':True}, {'confirm_before_operation':True}, {'min_press_ms':100}))
            for i in range(3 if template != kind else 2):
                for size in (16,18,20,24):
                    for color in ('#000000','#FFFFFF'):
                        candidates.append(dict(widget,blob_properties={f'label_state_{i}':'测试',
                            f'label_size_{i}':size,f'label_color_{i}':color}))
            candidates.extend(dict(widget,address=area+'-321') for area in ('LW','RW','RW_A','RWI','EM0','EM15'))
        if kind in ('multi_state_switch','moving_shape'):
            candidates.append(dict(widget,blob_properties={'use_vector':True}))
        candidates += [dict(widget,blob_properties={field:size}) for field in ('font_size','label_size')
                       for size in (12,14,16,18,20,24)]
        candidates += [dict(widget,blob_properties={'corner_radius':size}) for size in (4,8,12)]
        if kind=='bit_switch':
            from .bit_switch_blob import MODES
            candidates += [dict(widget,mode=mode) for mode in MODES]
        if kind=='function_key':
            candidates += [dict(widget,blob_properties={'window_no':number}) for number in (0,65535)]
        if kind=='numeric':
            from .numeric_blob import DATA_FORMATS
            candidates += [dict(widget,blob_properties={'data_format':value}) for value in DATA_FORMATS]
            candidates += [dict(widget,blob_properties={'integer_digits':d,'decimal_places':p})
                           for d,p in ((1,0),(8,4),(4,1),(5,2))]
        if cls=='CPartObject':
            candidates += [dict(widget,label='示例文字'),dict(widget,description='测试描述')]
            if kind!='text':
                candidates += [dict(widget,address=('LW-' if kind=='numeric' else 'LB-')+str(n)) for n in (0,65535)]
        for candidate in candidates:
            try:
                patched=encode(candidate)
                normalized,offsets,end=_normalize(patched,start,model)
                if end!=len(patched): continue
                confirm_strings(patched,offsets)
                model['types'].add(normalized[0])
                for i,(a,b) in enumerate(zip(reference,normalized)):
                    mask[i]|=a^b
            except (ValueError,TypeError,KeyError):
                continue
        # Discover the primary address field from the existing encoder, rather
        # than identifying address-like strings inside arbitrary object data.
        addresses=[]
        for area in ('LB','LW','RW','EM0'):
            try:
                patched=encode(dict(widget,address=area+'-12345'))
                normalized,offsets,end=_normalize(patched,start,model)
                tokens=[left for left,_ in model['strings'] if patched[offsets[left]+4:
                        offsets[left]+4+2*patched[offsets[left]+3]].decode('utf-16-le')=='12345']
                if end==len(patched) and len(tokens)==1:
                    confirm_strings(patched,offsets)
                    addresses.append((area,tokens[0],normalized))
                    for i,(a,b) in enumerate(zip(reference,normalized)): mask[i]|=a^b
            except (ValueError,TypeError,KeyError): pass
        model['mask']=bytes(mask)
        model['fixed_bits'] = ~int.from_bytes(mask, 'little')
        model['reference_bits'] = int.from_bytes(reference, 'little')
        if addresses:
            token=addresses[0][1]
            changed=[i for i in range(len(reference)) if len({a[2][i] for a in addresses})>1]
            if all(a[1]==token for a in addresses) and len(changed)<=1:
                model['address']=(token,changed[0] if changed else None,
                                  {a[2][changed[0]]:a[0] for a in addresses} if changed else {None:addresses[0][0]})
        # Only strings actually replaced by a verified encoder are variable.
        # All other bytes, including marker-like content, remain fingerprinted.
        model['strings']=[span for span in model['strings'] if span[0] in confirmed_strings]
        models.append(model)
    return models


def _matches_record(normalized, model):
    mask = model['mask']
    if len(normalized) != len(model['reference']):
        return False
    differences = (int.from_bytes(normalized, 'little') ^ model['reference_bits']) & model['fixed_bits']
    if not differences:
        return True
    if model['kind'] == 'text':
        # The sampled even sizes leave the low bit fixed. Permit only the
        # three additional 421s sizes, after normalizing both string lengths.
        size = 0x1F4 - model['record_start']
        return normalized[size] in (15, 17, 25) and differences == 1 << (8 * size)
    if model['kind'] != 'function_key':
        return False
    fixed = bytes(value & ~bits for value, bits in zip(normalized, mask))
    return hashlib.sha256(fixed).hexdigest() in _FUNCTION_KEY_SIGNATURES


def exact_records(data):
    """Return verified object spans; never search for candidate boundaries in payloads."""
    models=_models()
    if (not isinstance(data,bytes) or not 120<=len(data)<=20*1024*1024
            or data[:2]!=b'\xff\xff' or data[8:10]!=b'\xff\xff'
            or not any(data[40:101]==m['header'] for m in models)):
        return None
    return _scan_records(data, models, 101)


def _scan_records(data, models, count_offset):
    """Walk a validated archive header with only the supplied record signatures."""
    count=int.from_bytes(data[count_offset:count_offset+2],'little')
    if not 1<=count<=1024: return None
    records,classes,cursor,index=[],{},count_offset+2,1
    try:
        for _ in range(count):
            if data[cursor:cursor+2]==b'\xff\xff':
                cls=next((c for c,prefix in _CLASSES.items() if data.startswith(prefix,cursor)),None)
                if cls is None: return None
                classes[index]=cls
                index+=1
                cursor+=len(_CLASSES[cls])
            else:
                ref=int.from_bytes(data[cursor:cursor+2],'little')
                if ref<0x8000 or (cls:=classes.get(ref&0x7fff)) is None: return None
                cursor+=2
            matches=[]
            for model in models:
                if model['cls']!=cls or cursor>=len(data) or data[cursor] not in model['types']: continue
                try:
                    normalized,offsets,end=_normalize(data,cursor,model)
                except (ValueError,UnicodeError):
                    continue
                if _matches_record(normalized, model):
                    matches.append((model,offsets,end))
            if len(matches)!=1: return None
            model,offsets,end=matches[0]
            records.append((model,offsets,cursor,end))
            cursor=end
            index+=1
        return records if cursor==len(data) and len(records)==count else None
    except (ValueError,UnicodeError,IndexError,struct.error):
        return None


def translate_clipboard_archive(data, x, y):
    """Return translated bytes, or None when even one coordinate cannot be verified."""
    if any(type(v) is not int or not 0<=v<=65535 for v in (x,y)): return None
    records=exact_records(data)
    if not records: return None
    old=_RECT.unpack_from(data,24)
    l,t,r,b=old
    if not 0<=l<=r<=65535 or not 0<=t<=b<=65535: return None
    dx,dy=x-l,y-t
    writes={24:x,28:y,32:r+dx,36:b+dy}
    for model,offsets,start,_ in records:
        for group in [*model['rectangles'],*model['anchors']]:
            values=[]
            for i,offset in enumerate(group):
                pos=offsets.get(offset)
                if pos is None or any(offsets.get(offset+j)!=pos+j for j in range(4)): return None
                value=struct.unpack_from('<i',data,pos)[0]
                if not ((l<=value<=r) if i%2==0 else (t<=value<=b)): return None
                moved=value+(dx if i%2==0 else dy)
                if pos in writes and writes[pos]!=moved: return None
                writes[pos]=moved
                values.append(value)
            if len(group)==4 and (values[0]>values[2] or values[1]>values[3]): return None
    if any(not 0<=v<=65535 for v in writes.values()): return None
    result=bytearray(data)
    for offset,value in writes.items(): struct.pack_into('<i',result,offset,value)
    return bytes(result)


def archive_address_widgets(data, records=None):
    if records is None:
        records=exact_records(data)
    if not records: return []
    result=[]
    for model,offsets,start,_ in records:
        if info:=model.get('address'):
            token,area_offset,areas=info
            pos=offsets[token]
            digits=data[pos+4:pos+4+2*data[pos+3]].decode('utf-16-le')
            area=areas.get(data[offsets[area_offset]] if area_offset is not None else None)
            if area and digits.isdecimal():
                props={}
                if model['kind']=='numeric':
                    from .numeric_blob import DATA_FORMAT_OFFSET,DATA_FORMATS
                    code=data[offsets[DATA_FORMAT_OFFSET-model['record_start']]]
                    props['data_format']=next((name for name,values in DATA_FORMATS.items() if values[1]==code),
                                               '32-bit Unsigned')
                rect=tuple(struct.unpack_from('<i',data,offsets[i])[0] for i in model['rectangles'][0])
                result.append(dict(type=model['kind'],type_id=data[start],address=area+'-'+digits,
                                   x=rect[0],y=rect[1],width=rect[2]-rect[0]+1,height=rect[3]-rect[1]+1,
                                   blob_properties=props))
    return result
