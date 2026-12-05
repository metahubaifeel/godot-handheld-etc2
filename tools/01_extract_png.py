import json,os,struct,sys
e=json.load(open('/tmp/pck_entries.json'))
mapping=json.load(open('/tmp/kfp-srcmap.json'))
proj='/tmp/kfp-import/proj'
f=open('/tmp/yierpai.pck','rb')
n=0; total=0
for p,o,s in e:
    if not p.endswith('.ctex'): continue
    src=mapping[p]
    f.seek(0x70+o); d=f.read(s)
    if d[:4]!=b'GST2': continue
    fmt=struct.unpack('<I',d[48:52])[0]
    if fmt!=5: continue
    assert d[56:60]==b'PNG '
    if src.endswith('.svg'): src=src+'.png'
    dst=os.path.join(proj,src)
    os.makedirs(os.path.dirname(dst),exist_ok=True)
    open(dst,'wb').write(d[60:])
    n+=1; total+=s-60
print('extracted',n,'bytes',total)
