"""Exercise the real CalDAV service in an isolated Compose project; never run on production."""
import json, secrets, time, os
assert os.getenv('WORKSPACE_QA') == '1', 'This test creates synthetic managers and events; use an isolated fixture.'
from datetime import datetime, timedelta, timezone
from pathlib import Path
import httpx, icalendar

s=json.loads(Path('/data/registry.json').read_text())
c=httpx.Client(base_url='http://127.0.0.1:8090', timeout=45)
headers={'Authorization':'Bearer '+s['board_key']}
owner={'Remote-User':'owner','X-Workspace-Proxy':s['board_key'],'Origin':'https://mcp.example.test'}
def action(kind,**p):
    r=c.post('/internal/actions/'+kind,json=p,headers=headers)
    assert r.status_code==200, (kind,r.status_code,r.text)
    return r.json()
assert c.get('/internal/agenda',headers={'Authorization':'Bearer '+s['client_key']}).status_code==401
assert c.get('/board/api/agenda',headers={'Remote-User':'owner'}).status_code==401
suffix=secrets.token_hex(3)
a=action('manager_create',name='QA A '+suffix)
b=action('manager_create',name='QA B '+suffix)
start=(datetime.now(timezone.utc)+timedelta(days=1)).replace(hour=12,minute=0,second=0,microsecond=0)
end=start+timedelta(hours=1)
item=action('event_save',manager=a['id'],title='QA meeting',start=start.isoformat(),end=end.isoformat())
agenda=c.get('/internal/agenda',params={'day':start.date().isoformat()},headers=headers)
assert agenda.status_code==200,agenda.text
event=next(e for e in agenda.json()['events'] if e['id']==item['id'])
ca=c.post('/board/api/calendar-access',json={'manager':a['id']},headers=owner).json()
cb=c.post('/board/api/calendar-access',json={'manager':b['id']},headers=owner).json()
da=httpx.Client(base_url='http://radicale:5232',auth=(ca['username'],ca['password']),timeout=10)
db=httpx.Client(base_url='http://radicale:5232',auth=(cb['username'],cb['password']),timeout=10)
path='/'+ca['username']+'/calendar/'+item['id']
r=da.get(path);assert r.status_code==200,(r.status_code,r.text)
assert db.get(path).status_code in (403,404)
cal=icalendar.Calendar.from_ical(r.content)
cal.walk('VEVENT')[0]['SUMMARY']='Changed from phone'
r=da.put(path,content=cal.to_ical(),headers={'Content-Type':'text/calendar','If-Match':event['etag']})
assert r.status_code in (201,204),(r.status_code,r.text)
r=c.post('/internal/actions/event_save',headers=headers,json={'manager':a['id'],'resource':item['id'],'etag':event['etag'],'title':'stale','start':start.isoformat(),'end':end.isoformat()})
assert r.status_code==400
events=c.get('/internal/agenda',params={'day':start.date().isoformat()},headers=headers).json()['events']
event=next(e for e in events if e['id']==item['id'])
assert event['title']=='Changed from phone'
cal.walk('VEVENT')[0].add('rrule',{'freq':'daily','count':3})
r=da.put(path,content=cal.to_ical(),headers={'Content-Type':'text/calendar','If-Match':event['etag']})
assert r.status_code==204
events=c.get('/internal/agenda',params={'day':start.date().isoformat(),'days':7},headers=headers).json()['events']
rec=[e for e in events if e['id']==item['id']]
assert len(rec)==3 and all(e['recurring'] for e in rec)
new=c.post('/board/api/calendar-access',json={'manager':a['id']},headers=owner).json()
assert da.get(path).status_code==401,'Old CalDAV password still works'
da=httpx.Client(base_url='http://radicale:5232',auth=(new['username'],new['password']),timeout=10)
assert da.get(path).status_code==200
action('manager_archive',name=a['id'],transfer_to='Команда')
assert da.get(path).status_code==401
# Archiving must not silently hide future meetings.
events=c.get('/internal/agenda',params={'day':start.date().isoformat()},headers=headers).json()['events']
event=next(e for e in events if e['id']==item['id'])
assert event['archived_manager']
action('event_delete',manager=a['id'],resource=item['id'],etag=event['etag'])
print(json.dumps({'caldav_two_way':True,'foreign_calendar_denied':True,'etag_conflict':True,'recurrence':True,'credential_revocation':True,'customer_escalation_denied':True}))
