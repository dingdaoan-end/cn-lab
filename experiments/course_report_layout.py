"""Word layout primitives: native numbering, three-line tables and OMML."""
import re
import copy
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from docx.enum.text import WD_ALIGN_PARAGRAPH

def el(tag,*children,**attrs):
    node=OxmlElement(tag)
    for key,value in attrs.items():node.set(qn(tag.split(':')[0]+':'+key),str(value))
    for child in children:node.append(child)
    return node

def mr(value):
    text=el('m:t');text.text=value
    return el('m:r',el('w:rPr',el('w:rFonts',ascii='Cambria Math',hAnsi='Cambria Math'),el('w:sz',val=22)),text)

def sub(base,index):return el('m:sSub',el('m:e',mr(base)),el('m:sub',mr(index)))
def frac(num,den):return el('m:f',el('m:fPr',el('m:type',val='bar')),el('m:num',mr(num)),el('m:den',mr(den)))
def delim(left,right,*content):return el('m:d',el('m:dPr',el('m:begChr',val=left),el('m:endChr',val=right)),el('m:e',*content))

def fixed_math(number):
    if number=='3-2':return el('m:oMath',mr('N = '),delim('⌈','⌉',frac('50000','1380')),mr(' = 37'))
    if number=='3-8':
        product=el('m:nary',el('m:naryPr',el('m:chr',val='∏'),el('m:limLoc',val='undOvr')),
            el('m:sub',mr('m = 1')),el('m:sup',delim('⌈','⌉',frac('N','G'))),
            el('m:e',el('m:sSup',el('m:e',delim('(',')',mr('1 − p'))),el('m:sup',sub('g','m'))),
               delim('(',')',mr('1 + '),sub('g','m'),mr('p'))))
        return el('m:oMath',sub('P','FLR,XOR'),mr(' = 1 − '),product)
    if number=='3-11':return el('m:oMath',sub('p','c'),mr(' = max'),delim('(',')',mr('0, 1 − '),frac('37','N + K')))
    if number=='6-1':return el('m:oMath',delim('(',')',mr('m + 1')),sub('T','hb'),mr(' + J < min'),delim('(',')',sub('T','NAT,min'),mr(', 30 s')))

def configure_numbering(doc):
    root=doc.part.numbering_part.element
    abstract_id=max([int(n.get(qn('w:abstractNumId'))) for n in root.findall(qn('w:abstractNum'))]+[-1])+1
    num_id=max([int(n.get(qn('w:numId'))) for n in root.findall(qn('w:num'))]+[0])+1
    abstract=el('w:abstractNum',abstractNumId=abstract_id)
    abstract.append(el('w:multiLevelType',val='multilevel'))
    for level in range(3):
        style=doc.styles[f'Heading {level+1}']
        lvl=el('w:lvl',ilvl=level)
        for child in [el('w:start',val=1),el('w:numFmt',val='decimal'),el('w:pStyle',val=style.style_id),
                      el('w:suff',val='space'),el('w:lvlText',val='.'.join('%'+str(k+1) for k in range(level+1))),
                      el('w:lvlJc',val='left'),el('w:pPr',el('w:ind',left=0,hanging=0))]:lvl.append(child)
        abstract.append(lvl)
        pr=style.element.get_or_add_pPr()
        for old in list(pr):
            if old.tag in [qn('w:numPr'),qn('w:ind'),qn('w:tabs')]:pr.remove(old)
        pr.insert_element_before(el('w:numPr',el('w:ilvl',val=level),el('w:numId',val=num_id)),
                                 'w:suppressLineNumbers','w:pBdr','w:shd','w:tabs','w:spacing','w:ind','w:outlineLvl')
        pr.get_or_add_ind().set(qn('w:left'),'0')
    first_num=root.find(qn('w:num'))
    if first_num is not None:first_num.addprevious(abstract)
    else:root.append(abstract)
    root.append(el('w:num',el('w:abstractNumId',val=abstract_id),numId=num_id))

def style_table(t,layout=False):
    """Data: three horizontal rules. Layout: no visible rules or header."""
    pr=t._tbl.tblPr
    for old in list(pr):
        if old.tag in [qn('w:tblBorders'),qn('w:tblLook'),qn('w:tblStyle')]:pr.remove(old)
    pr.insert_element_before(el('w:tblBorders',*[el('w:'+s,val='nil') for s in ['top','left','bottom','right','insideH','insideV']]),
                             'w:shd','w:tblLayout','w:tblCellMar','w:tblLook')
    for ri,row in enumerate(t.rows):
        trpr=row._tr.get_or_add_trPr()
        for tag in ['cantSplit','tblHeader']:
            for old in trpr.findall(qn('w:'+tag)):trpr.remove(old)
        trpr.append(el('w:cantSplit'))
        if ri==0 and not layout:trpr.append(el('w:tblHeader'))
        for cell in row.cells:
            pr=cell._tc.get_or_add_tcPr()
            for old in pr.findall(qn('w:tcBorders')):pr.remove(old)
            borders=el('w:tcBorders')
            for side in ['top','left','bottom','right','insideH','insideV']:
                keep=not layout and ((ri==0 and side in ['top','bottom']) or (ri==len(t.rows)-1 and side=='bottom'))
                borders.append(el('w:'+side,val='single' if keep else 'nil',**({'sz':6 if ri==0 and side=='bottom' else 12,'color':'000000'} if keep else {})))
            pr.insert_element_before(borders,'w:shd','w:noWrap','w:tcMar','w:textDirection','w:tcFitText','w:vAlign','w:hideMark')

def equation_table(doc,latex,number,transform,convert,width=14.66):
    t=doc.add_table(rows=1,cols=3);t.autofit=False;t.alignment=1
    widths=[1.4,width-2.8,1.4]
    for col,w in zip(t.columns,widths):col.width=Cm(w)
    style_table(t,layout=True)
    for i,cell in enumerate(t.rows[0].cells):
        cell.width=Cm(widths[i]);cell.vertical_alignment=1
        p=cell.paragraphs[0];p.paragraph_format.first_line_indent=Pt(0)
        p.paragraph_format.line_spacing=1;p.paragraph_format.space_before=Pt(4);p.paragraph_format.space_after=Pt(4)
        p.alignment=[WD_ALIGN_PARAGRAPH.LEFT,WD_ALIGN_PARAGRAPH.CENTER,WD_ALIGN_PARAGRAPH.RIGHT][i]
    from lxml import etree
    math=fixed_math(number)
    if math is None:math=copy.deepcopy(transform(etree.fromstring(convert(latex).encode())).getroot())
    for f in math.iter(qn('m:f')):
        prop=f.find(qn('m:fPr'))
        if prop is None:prop=el('m:fPr');f.insert(0,prop)
        if prop.find(qn('m:type')) is None:prop.insert(0,el('m:type',val='bar'))
    for r in math.iter(qn('m:r')):
        pr=r.find(qn('w:rPr'))
        if pr is None:pr=el('w:rPr');r.insert(1 if r.find(qn('m:rPr')) is not None else 0,pr)
        for old in pr.findall(qn('w:sz')):pr.remove(old)
        pr.append(el('w:sz',val=22))
    t.cell(0,1).paragraphs[0]._p.append(math)
    run=t.cell(0,2).paragraphs[0].add_run('('+number+')');run.font.name='Times New Roman';run.font.size=Pt(11)
    # Word coalesces adjacent tables on save. An actual separating paragraph
    # preserves each equation's single, indivisible three-cell row.
    sep=doc.add_paragraph();sep.paragraph_format.line_spacing=Pt(1)
    sep.paragraph_format.space_before=Pt(0);sep.paragraph_format.space_after=Pt(0)
    sep.add_run().font.size=Pt(1)
    return t
