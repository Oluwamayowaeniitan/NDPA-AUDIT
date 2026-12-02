# Project author: Oluwamayowa
# Per-assignment questionnaire snapshots and progress breakdowns.
import copy
from flask import current_app
from .db import get_db

VALID={'Yes','Partially','No','Not Applicable'}

def assignment_questionnaire(task):
    output=copy.deepcopy(current_app.config['QUESTIONNAIRE'])
    rows=get_db().execute('''SELECT cq.* FROM task_custom_questions tq
        JOIN custom_questions cq ON cq.id=tq.question_id
        WHERE tq.task_id=? ORDER BY cq.rowid''',(task['id'],)).fetchall()
    for row in rows:
        sheet=next(s for s in output['sheets'] if s['key']==row['tab'])
        group=next((g for g in sheet['groups'] if g['name']==row['group_name']),None)
        if group is None:
            group={'name':row['group_name'],'questions':[]}
            sheet['groups'].append(group)
        group['questions'].append({'id':row['id'],'question':row['question'],
                'evidence':row['evidence'],'area':row['group_name'],
                'excel_sheet':2 if row['tab']=='annex' else 3,
                'excel_row':None,'custom':True})
    return output

def flatten(sheets):
    return {q['id']:q for sh in sheets for group in sh['groups'] for q in group['questions']}

def progress_for(task,questionnaire=None,responses=None):
    questionnaire=questionnaire or assignment_questionnaire(task)
    if responses is None:
        responses={r['question_id']:r['status'] for r in get_db().execute(
            'SELECT question_id,status FROM responses WHERE task_id=?',(task['id'],)).fetchall()}
    result=[]; total_count=0; answered_count=0
    for sheet in questionnaire['sheets']:
        groups=[]; st=0;sa=0
        for group in sheet['groups']:
            n=len(group['questions']); a=sum(1 for q in group['questions'] if responses.get(q['id']) in VALID)
            status='Completed' if n and a==n else 'In progress' if a else 'Not started'
            groups.append({'name':group['name'],'answered':a,'total':n,'status':status})
            st+=n;sa+=a
        result.append({'name':sheet['name'],'key':sheet['key'],'groups':groups,
            'total':st,'answered':sa,'status':'Completed' if st and st==sa else 'In progress' if sa else 'Not started'})
        total_count+=st;answered_count+=sa
    return {'sections':result,'total':total_count,'answered':answered_count,
            'status':'Completed' if total_count and total_count==answered_count else 'In progress' if answered_count else 'Not started'}
