"""Deterministic page-local address ranges and linked-component allocation."""
from copy import deepcopy
import re

_LOCAL = re.compile(r'(LB|LW|RW|RW_A|RWI|EM(?:[0-9]|1[0-5])|LW_Bit|RW_Bit|RW_A_Bit|RBI)-(\d+)',re.I)
_RELATED = {'read_address','write_address','security_address','secondary_bit_address',
            'write_bit_address','input_trigger_address','dynamic_scale_address','dynamic_limit_address'}


def references(widget):
    props = widget.get('blob_properties') or {}
    for field, value in [('address',widget.get('address')),*[(k,props.get(k)) for k in sorted(_RELATED)]]:
        match = _LOCAL.fullmatch(value) if isinstance(value,str) else None
        if not match:
            continue
        area, number = match[1].upper(), int(match[2])
        width = 1 if area in {'LB','RBI','LW_BIT','RW_BIT','RW_A_BIT'} or 'bit' in field else (
            max(1,int(props.get('word_count',1))) if widget.get('type')=='ascii' else
            2 if str(props.get('data_format','')).startswith('32-bit') else 1)
        if not 0 <= number <= 65535 or number+width>65536:
            raise ValueError('本机地址范围超出可分配范围。')
        yield field, value, area, number, width


def occupied(widgets):
    result = {}
    for widget in widgets:
        for _,_,area,start,width in references(widget):
            result.setdefault(area,set()).update(range(start,start+width))
    return result


def remap(widgets, used):
    result = deepcopy(widgets)
    groups = {}
    for widget in result:
        for _,value,area,start,width in references(widget):
            key = area,start
            groups[key] = max(groups.get(key,0),width)
    blocked = {area:set(numbers) for area,numbers in used.items()}
    for (area,start),width in groups.items():
        blocked.setdefault(area,set()).update(range(start,start+width))
    mapping, warnings = {}, []
    for (area,start),width in groups.items():
        target = start
        if set(range(start,start+width)) & used.get(area,set()):
            target += 1
            while target+width<=65536 and any(i in blocked[area] for i in range(target,target+width)):
                target += 1
            if target+width>65536:
                raise ValueError('本页可用地址不足，请调整组件地址后重试。')
            warnings.append(f'同页地址已占用，已自动顺延：{area}-{start} → {area}-{target}')
        mapping[area,start] = target
        blocked[area].update(range(target,target+width))
    for widget in result:
        for field,_,area,start,_ in list(references(widget)):
            # Retain the canonical spelling expected by the verified encoders.
            name = {'LW_BIT':'LW_Bit','RW_BIT':'RW_Bit','RW_A_BIT':'RW_A_Bit'}.get(area,area)
            value = f'{name}-{mapping[area,start]}'
            if field=='address': widget[field]=value
            else: widget['blob_properties'][field]=value
    return result,warnings
