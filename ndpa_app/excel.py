# Project author: Oluwamayowa
"""Preserve the edited Excel template, patching only response/input cells.

Uses standard-library OOXML ZIP/XML processing to avoid a heavyweight spreadsheet
runtime dependency. All original worksheet names, layout, styles, and validation
are preserved. Never parses or executes Excel formulas from untrusted clients.
"""
import csv
import copy
import io
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET
from flask import current_app

XNS='http://schemas.openxmlformats.org/spreadsheetml/2006/main'
M='{'+XNS+'}'
ET.register_namespace('', XNS)
for prefix,uri in {
 'r':'http://schemas.openxmlformats.org/officeDocument/2006/relationships',
 'mc':'http://schemas.openxmlformats.org/markup-compatibility/2006',
 'x14ac':'http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac',
 'x14':'http://schemas.microsoft.com/office/spreadsheetml/2009/9/main',
 'xr':'http://schemas.microsoft.com/office/spreadsheetml/2014/revision',
 'xr2':'http://schemas.microsoft.com/office/spreadsheetml/2015/revision2',
 'xr3':'http://schemas.microsoft.com/office/spreadsheetml/2016/revision3',
}.items():
    ET.register_namespace(prefix,uri)

def write_string(root,cell_ref,value):
    cell=root.find('.//'+M+'sheetData/'+M+'row/'+M+'c[@r="'+cell_ref+'"]')
    if cell is None:
        raise ValueError('Expected template cell missing: '+cell_ref)
    for child in list(cell):
        if child.tag in (M+'v',M+'is',M+'f'):
            cell.remove(child)
    cell.set('t','inlineStr')
    ins=ET.SubElement(cell,M+'is')
    txt=ET.SubElement(ins,M+'t')
    txt.set('{http://www.w3.org/XML/1998/namespace}space','preserve')
    txt.text=str(value or '')[:32767]

def build_excel(task, answer_rows, attachment_rows, sheets):
    replies={r['question_id']:r for r in answer_rows}
    evidence={}
    for row in attachment_rows:
        evidence.setdefault(row['question_id'],[]).append(archive_path(row))
    updates={
      'xl/worksheets/sheet1.xml':{
        'C8':task['organization'], 'G8':(task['submitted_at'] or task['updated_at'])[:10],
        'C9':task['client_name']+' <'+task['client_email']+'>', 'G9':task['contact_role'] or '',
      },
      'xl/worksheets/sheet2.xml':{}, 'xl/worksheets/sheet3.xml':{},
    }
    additional={2:[],3:[]}
    for sh in sheets:
        for group in sh['groups']:
            for q in group['questions']:
                qid=q['id']; reply=replies.get(qid)
                comment=reply['notes'] if reply else ''
                files=evidence.get(qid,[])
                if files:
                    comment=(''+comment+'\n' if comment else '')+'Attached in ZIP: '+', '.join(files)
                if q.get('custom'):
                    additional[q['excel_sheet']].append((q,reply['status'] if reply else '',comment))
                    continue
                out=updates['xl/worksheets/sheet'+str(q['excel_sheet'])+'.xml']
                out['D'+str(q['excel_row'])]=reply['status'] if reply else ''
                out['F'+str(q['excel_row'])]=comment
    template=Path(current_app.config['TEMPLATE_PATH'])
    output=io.BytesIO()
    with zipfile.ZipFile(template) as src,zipfile.ZipFile(output,'w') as dst:
        for info in src.infolist():
            contents=src.read(info.filename)
            if info.filename in updates:
                root=ET.fromstring(contents)
                for col,val in updates[info.filename].items():
                    write_string(root,col,val)
                if info.filename in ('xl/worksheets/sheet2.xml','xl/worksheets/sheet3.xml'):
                    sheetnum=2 if info.filename.endswith('sheet2.xml') else 3
                    append_custom_rows(root,additional[sheetnum])
                contents=ET.tostring(root,encoding='utf-8',xml_declaration=True)
                # ElementTree drops unused namespace declarations even when
                # mc:Ignorable still mentions their prefixes. Restore them
                # so Excel does not request an XML repair on opening.
                for prefix,uri in {
                    'x14ac':'http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac',
                    'xr':'http://schemas.microsoft.com/office/spreadsheetml/2014/revision',
                    'xr2':'http://schemas.microsoft.com/office/spreadsheetml/2015/revision2',
                    'xr3':'http://schemas.microsoft.com/office/spreadsheetml/2016/revision3',
                }.items():
                    marker=('xmlns:'+prefix+'=').encode()
                    if marker not in contents:
                        contents=contents.replace(b'<worksheet ',(f'<worksheet xmlns:{prefix}="{uri}" ').encode(),1)
            dst.writestr(info,contents)
    return output.getvalue()

def append_custom_rows(root, items):
    """Extend the same original checklist with styled rows for admin-created questions."""
    if not items:return
    sheet_data=root.find(M+'sheetData')
    last=int(sheet_data[-1].get('r'))
    template_row=sheet_data[-1]
    for question,status,comments in items:
        last+=1
        row=copy.deepcopy(template_row)
        row.set('r',str(last))
        for cell in row:
            if cell.tag!=M+'c':continue
            ref=cell.get('r') or 'A'
            column=re.match(r'[A-Z]+',ref).group()
            cell.set('r',column+str(last))
            for element in list(cell):
                if element.tag in (M+'f',M+'v',M+'is'):cell.remove(element)
            value={'A':question['id'],'B':question['area'],'C':question['question'],
                'D':status,'E':question['evidence'],'F':comments}.get(column,'')
            if value:
                cell.set('t','inlineStr')
                inline=ET.SubElement(cell,M+'is');txt=ET.SubElement(inline,M+'t')
                txt.text=str(value)[:32767]
            else:
                cell.attrib.pop('t',None)
        sheet_data.append(row)
    dimension=root.find(M+'dimension')
    if dimension is not None:
        original=dimension.get('ref','A1:F1'); end_col=re.search(r'([A-Z]+)[0-9]+$',original)
        dimension.set('ref','A1:'+(end_col.group(1) if end_col else 'F')+str(last))

def safe_filename(name):
    return re.sub(r'[^A-Za-z0-9._ -]+','_',name).strip(' ._')[:110] or 'evidence'

def archive_path(row):
    group = row['question_id'] if row['question_id'] else 'general'
    return f'evidence/{group}/{row["id"]:04d}_{safe_filename(row["original_name"])}'

def build_evidence_zip(task, attachment_rows):
    output=io.BytesIO()
    root=Path(current_app.config['UPLOAD_DIR'])
    with zipfile.ZipFile(output,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as z:
        manifest=io.StringIO(newline='')
        writer=csv.writer(manifest)
        writer.writerow(['Question ID','Original file name','Archive path','Size bytes','Uploaded UTC'])
        for row in attachment_rows:
            loc=archive_path(row)
            writer.writerow([row['question_id'] or 'General',row['original_name'],loc,row['size'],row['uploaded_at']])
            file_path=root/str(task['id'])/row['stored_name']
            if not file_path.is_file():
                raise FileNotFoundError(f'Uploaded evidence missing: {row["id"]}')
            z.write(file_path,loc)
        z.writestr('EVIDENCE_MANIFEST.csv',manifest.getvalue().encode('utf-8-sig'))
        z.writestr('README.txt',('NDPA evidence package\nClient: '+task['organization']+'\nTask: '+str(task['id'])+'\n\nFiles are listed in EVIDENCE_MANIFEST.csv and grouped by the applicable question.\n').encode('utf-8'))
    return output.getvalue()
