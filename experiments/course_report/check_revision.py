from pathlib import Path
import json,re,zipfile
from lxml import etree
from docx import Document
from docx.oxml.ns import qn
from PIL import Image,ImageOps,ImageDraw

root=Path(__file__).resolve().parents[2]
path=root/'AIGlass_AR通信架构设计与实验报告_课程报告.docx'
d=Document(path);errors=[];equations={};data=0
for p in d.paragraphs:
    if p.style.name in ['Heading 1','Heading 2','Heading 3']:
        if re.match(r'^\d+(\.\d+)*\s+',p.text):errors.append('Literal number in heading: '+p.text)
for ti,t in enumerate(d.tables):
    eq=t._tbl.xpath('.//m:oMath')
    if eq:
        assert len(t.columns)==3 and len(t.rows)==1
        num=t.cell(0,2).text.strip('()');equations[num]=eq[0]
        assert not t.cell(0,0).text
    elif ti>=2:data+=1
    for ri,row in enumerate(t.rows):
        assert row._tr.trPr.find(qn('w:cantSplit')) is not None,(ti,ri)
        if not eq and ti>=2:
            if ri==0:assert row._tr.trPr.find(qn('w:tblHeader')) is not None
            for cell in row.cells:
                borders=cell._tc.get_or_add_tcPr().find(qn('w:tcBorders'))
                for side in ['left','right','insideH','insideV']:
                    edge=borders.find(qn('w:'+side))
                    if edge is not None:assert edge.get(qn('w:val')) in ('nil','none')
                for side in ['top','bottom']:
                    n=borders.find(qn('w:'+side));keep=(ri==0 and side in ['top','bottom']) or (ri==len(t.rows)-1 and side=='bottom')
                    assert n.get(qn('w:val'))==('single' if keep else 'nil')
                    if keep:assert n.get(qn('w:sz'))==('6' if ri==0 and side=='bottom' else '12')
assert len(equations)==13
ns={'m':'http://schemas.openxmlformats.org/officeDocument/2006/math'}
assert equations['3-2'].xpath('.//m:f',namespaces=ns)
assert equations['3-2'].xpath('.//m:begChr[@m:val="⌈"]',namespaces=ns)
assert equations['3-8'].xpath('.//m:naryPr/m:chr[@m:val="∏"]',namespaces=ns)
assert equations['3-11'].xpath('.//m:f',namespaces=ns)
for key in ['3-11','6-1']:
    # Word omits explicit default parentheses when normalizing OMML on save.
    delimiters=equations[key].xpath('.//m:d/m:dPr',namespaces=ns)
    assert any(p.find(qn('m:begChr')) is None or p.find(qn('m:begChr')).get(qn('m:val'))=='(' for p in delimiters)
assert not errors
result={'native_equations':len(equations),'data_tables':data,'layout_tables':len(d.tables)-data,
        'all_rows_cantSplit':True,'all_data_headers_repeat':True,'three_line_rules_pt':[1.5,.75,1.5],
        'four_equations_structurally_verified':True,'literal_heading_prefixes':0,'errors':errors}
(Path(__file__).parent/'revision_checks.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
preview=Path(__file__).parent/'revised_preview'
files=sorted(preview.glob('page-*.jpg'))
for start in range(0,len(files),6):
    canvas=Image.new('RGB',(1440,1400),'#dadde2');draw=ImageDraw.Draw(canvas)
    for j,p in enumerate(files[start:start+6]):
        im=Image.open(p);im.thumbnail((460,650))
        x=(j%3)*480+(480-im.width)//2;y=(j//3)*700+25
        canvas.paste(im,(x,y));draw.text((x,y-17),p.stem,fill='black')
    canvas.save(preview/f'contact-{start//6}.jpg',quality=90)
print(json.dumps(result,ensure_ascii=False))
