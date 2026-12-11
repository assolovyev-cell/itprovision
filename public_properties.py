"""SEC-01: default-deny public property projection, independent of price selection."""
import re
import logging
import math
import unicodedata
from decimal import Decimal, InvalidOperation

# code, canonical name, exact aliases, validator, allowed units/values
REGISTRY = (
 ('cpu_model','Модель процессора',('CPU Model','Processor Model','Процессор'),'text',()),
 ('cpu_count','Количество процессоров',('CPU Count','Number of CPUs'),'integer',()),
 ('memory_capacity','Объём оперативной памяти',('RAM Capacity','Memory Capacity','Оперативная память'),'quantity',('GB','TB','MB','ГБ','ТБ','МБ')),
 ('memory_type','Тип оперативной памяти',('Memory Type','RAM Type'),'enum',('DDR3','DDR4','DDR5','LPDDR4','LPDDR5')),
 ('memory_slots','Количество слотов памяти',('Memory Slots',),'integer',()),
 ('storage_capacity','Объём накопителя',('Storage Capacity','Ёмкость накопителя'),'quantity',('GB','TB','MB','ГБ','ТБ','МБ')),
 ('storage_type','Тип накопителя',('Storage Type',),'enum',('SSD','HDD','NVMe','SAS','SATA')),
 ('drive_bays','Количество отсеков для дисков',('Drive Bays',),'integer',()),
 ('raid_controller','RAID-контроллер',('RAID Controller',),'text',()),
 ('gpu_model','Модель графического ускорителя',('GPU Model','Graphics Adapter','Модель GPU'),'text',()),
 ('gpu_memory','Память графического ускорителя',('GPU Memory','Video Memory','Память видеокарты'),'quantity',('GB','TB','MB','ГБ','ТБ','МБ')),
 ('network_ports','Количество сетевых портов',('Network Ports','Сетевые порты'),'integer',()),
 ('network_speed','Скорость сетевых портов',('Network Speed','Port Speed'),'quantity',('Gbps','Mbps','Гбит/с','Мбит/с')),
 ('form_factor','Форм-фактор',('Form Factor',),'enum',('1U','2U','3U','4U','5U','6U','7U','8U','Tower','Rack','ATX','MicroATX','Mini-ITX')),
 ('rack_units','Высота корпуса',('Rack Units','Height in U','Высота в юнитах'),'quantity',('U','RU')),
 ('power_supply','Блок питания',('Power Supply',),'text',()),
 ('power_redundancy','Резервирование питания',('Power Redundancy',),'enum',('1+1','2+1','2+2','N+1','N+N')),
 ('operating_system','Операционная система',('Operating System',),'enum',('Linux','Windows Server','Ubuntu','Debian','Без ОС')),
 ('warranty','Гарантия',('Warranty',),'quantity',('months','years','мес','лет','год','года')),
 ('dimensions','Габариты',('Dimensions',),'dimensions',()),
 ('weight','Вес',('Weight','Масса'),'quantity',('kg','g','кг','г')),
)

def _key(value):
    return ' '.join(unicodedata.normalize('NFC',value).casefold().split())

ALIASES={}
for entry in REGISTRY:
    for alias in (entry[1],*entry[2]):
        key=_key(alias)
        if key in ALIASES and ALIASES[key]!=entry:
            raise RuntimeError('Conflicting public property aliases')
        ALIASES[key]=entry

# Conservative text syntax; no markup, URLs, emails, control characters or
# free-form notes. This is not a guarantee of semantic confidentiality.
_SENSITIVE=re.compile(r'(?i)\b(?:supplier|password|token|secret|api[_ -]?key|procurement|purchase|margin|internal|debug|ocs|softtroni|3logic)\b|поставщик|закупоч|себестоим|маржа|пароль|секрет|токен')

def _value(raw, entry):
    if isinstance(raw,bool) or not isinstance(raw,(str,int,float,Decimal)):
        return None
    if isinstance(raw,float) and not math.isfinite(raw): return None
    if isinstance(raw,Decimal) and not raw.is_finite(): return None
    original=unicodedata.normalize('NFC',str(raw))
    if any(unicodedata.category(c).startswith('C') for c in original): return None
    text=original.strip()
    if not text or len(text)>120 or any(unicodedata.category(c).startswith('C') for c in text):
        return None
    if _SENSITIVE.search(text) or re.search(r"(?i)\b(?:www\.|https?\b|ftp\b)|(?:\b[\w-]+\.(?:com|ru|net|org|io|local)\b)",text): return None
    kind, allowed=entry[3:]
    if kind=='enum':
        return next((v for v in allowed if v.casefold()==text.casefold()),None)
    if kind=='integer':
        if not re.fullmatch(r'[0-9]{1,6}',text): return None
        return str(int(text))
    if kind=='quantity':
        match=re.fullmatch(r'([0-9]{1,9}(?:\.[0-9]{1,4})?)\s*([^\s]+)',text)
        if not match: return None
        unit=next((v for v in allowed if v.casefold()==match[2].casefold()),None)
        if not unit: return None
        try: number=Decimal(match[1])
        except InvalidOperation: return None
        if not number.is_finite() or number<=0: return None
        return f'{format(number.normalize(),"f")} {unit}'
    if kind=='dimensions':
        return text if re.fullmatch(r'[0-9. ]+(?:[xх×][0-9. ]+){1,2}\s*(?:mm|cm|мм|см)',text,re.I) else None
    # Restrict free text to product-like words. Reject markdown link syntax,
    # URL delimiters, and punctuation that can inject markup.
    if not re.fullmatch(r'[\w .,+()\-®™]+',text) or '_' in text:
        return None
    return text

def project_properties(raw):
    """Return canonical pairs in registry order; conflicts are omitted."""
    if not isinstance(raw,list): return []
    values={}; conflicts=set()
    for prop in raw:
        if not isinstance(prop,dict): continue
        name=prop.get('name') or prop.get('key') or prop.get('label')
        if not isinstance(name,str): continue
        entry=ALIASES.get(_key(name))
        if not entry: continue
        code=entry[0]; value=_value(prop.get('value'),entry)
        if value is None:
            conflicts.add(code); continue
        if code in values and values[code]!=value: conflicts.add(code)
        values[code]=value
    for code in sorted(conflicts):
        logging.getLogger(__name__).debug("SEC-01 rejected attribute code=%s reason=invalid_or_conflicting_value", code)
    return [(e[1],values[e[0]]) for e in REGISTRY if e[0] in values and e[0] not in conflicts]

def render_specs(pairs):
    def escape(text):
        return re.sub(r'([\\`*_{}\[\]<>#!|])',r'\\\1',text)
    return '\n'.join(f'- **{escape(name)}**: {escape(value)}' for name,value in pairs)
