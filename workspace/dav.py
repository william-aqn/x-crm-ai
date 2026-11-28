"""CalDAV adapter: conditional writes and recurrence-aware bounded reads."""
import os
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from xml.sax.saxutils import escape

from panel_i18n import board_text

import httpx
import icalendar
import recurring_ical_events
from defusedxml import ElementTree as ET

BASE = os.getenv('RADICALE_URL', 'http://radicale:5232').rstrip('/')
NS = {'d': 'DAV:', 'c': 'urn:ietf:params:xml:ns:caldav'}
RESOURCE = re.compile(r'[A-Za-z0-9_.-]{1,180}\.ics')


def instant(value):
    d = datetime.fromisoformat(value)
    if d.tzinfo is None:
        raise ValueError(board_text('calendar.timezone_required'))
    return d


class DAV:
    def __init__(self, password):
        self.client = httpx.Client(base_url=BASE, auth=('board-service', password), timeout=20, follow_redirects=False)

    def close(self):
        self.client.close()

    def request(self, method, path, *, allow=(), **kw):
        result = self.client.request(method, path, **kw)
        if result.status_code in (409, 412):
            raise ValueError(board_text('calendar.conflict_other_device'))
        if result.status_code not in allow:
            result.raise_for_status()
        return result

    def collection(self, manager):
        return '/' + manager['login'] + '/calendar/'

    def ensure(self, m):
        # Standard MKCALENDAR; no filesystem manipulation of Radicale's collection tree.
        probe = self.client.request('PROPFIND', self.collection(m), headers={'Depth': '0'},
            content=b'<d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/></d:prop></d:propfind>')
        if probe.status_code == 207:
            if ET.fromstring(probe.content).find('.//c:calendar', NS) is not None:
                return
            raise ValueError(board_text('calendar.collection_conflict'))
        if probe.status_code != 404:
            probe.raise_for_status()
        parent = self.client.request('MKCOL', '/' + m['login'] + '/')
        if parent.status_code not in (201, 405):
            parent.raise_for_status()
        body = ('<c:mkcalendar xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:set><d:prop>'
                '<d:displayname>' + escape(m['name']) + '</d:displayname>'
                '<c:supported-calendar-component-set><c:comp name="VEVENT"/></c:supported-calendar-component-set>'
                '</d:prop></d:set></c:mkcalendar>')
        response = self.client.request('MKCALENDAR', self.collection(m), content=body.encode(),
                                       headers={'Content-Type': 'application/xml'})
        if response.status_code not in (201, 405):
            response.raise_for_status()

    def events(self, m, start, end, tz):
        utc = lambda d: d.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        body = ('<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop>'
                '<d:getetag/><c:calendar-data/></d:prop><c:filter><c:comp-filter name="VCALENDAR">'
                '<c:comp-filter name="VEVENT"><c:time-range start="' + utc(start) + '" end="' + utc(end) +
                '"/></c:comp-filter></c:comp-filter></c:filter></c:calendar-query>')
        response = self.request('REPORT', self.collection(m), content=body.encode(),
                                headers={'Depth': '1', 'Content-Type': 'application/xml'})
        if len(response.content) > 8 * 1024 * 1024:
            raise ValueError(board_text('calendar.too_many_events'))
        rows = []
        for entry in ET.fromstring(response.content).findall('d:response', NS):
            content = entry.find('.//c:calendar-data', NS)
            if content is None or not content.text:
                continue
            resource = entry.findtext('d:href', '', NS).rstrip('/').rsplit('/', 1)[-1]
            if not RESOURCE.fullmatch(resource):
                continue
            cal = icalendar.Calendar.from_ical(content.text)
            recurring = any('RRULE' in e or 'RECURRENCE-ID' in e for e in cal.walk('VEVENT'))
            for e in recurring_ical_events.of(cal).between(start, end):
                if str(e.get('STATUS', '')) == 'CANCELLED':
                    continue
                begin = e.decoded('DTSTART')
                finish = e.decoded('DTEND', begin + timedelta(hours=1) if isinstance(begin, datetime) else begin + timedelta(days=1))
                all_day = not isinstance(begin, datetime)
                def serialize(d):
                    if isinstance(d, datetime):
                        return (d.replace(tzinfo=tz) if d.tzinfo is None else d).isoformat()
                    return d.isoformat()
                rows.append(dict(id=resource, uid=str(e.get('UID', '')), etag=entry.findtext('.//d:getetag', '', NS),
                    manager_id=m['id'], manager_name=m['name'], color=m['color'], title=str(e.get('SUMMARY', 'Встреча')),
                    start=serialize(begin), end=serialize(finish), all_day=all_day, recurring=recurring,
                    location=str(e.get('LOCATION', '')), description=str(e.get('DESCRIPTION', ''))))
                if len(rows) > 2000:
                    raise ValueError(board_text('calendar.too_many_recurrences'))
        return rows

    def save(self, m, title, start, end, location='', description='', resource=None, etag=None, *, all_day=False, create_resource=None):
        parse = date.fromisoformat if all_day else instant
        a, b = parse(start), parse(end)
        if not title.strip() or len(title) > 200 or b <= a or b - a > timedelta(days=31):
            raise ValueError(board_text('calendar.invalid_event'))
        if len(location) > 400 or len(description) > 8000:
            raise ValueError(board_text('calendar.description_too_long'))
        if resource:
            if not RESOURCE.fullmatch(resource) or not etag:
                raise ValueError(board_text('calendar.revision_required'))
            response = self.request('GET', self.collection(m) + resource)
            if response.headers.get('etag') != etag:
                raise ValueError(board_text('calendar.conflict'))
            cal = icalendar.Calendar.from_ical(response.content)
            events = cal.walk('VEVENT')
            if len(events) != 1 or 'RRULE' in events[0] or 'RECURRENCE-ID' in events[0]:
                raise ValueError(board_text('calendar.edit_series_on_phone'))
            event = events[0]
        else:
            resource = create_resource or (secrets.token_hex(16) + '.ics')
            if not RESOURCE.fullmatch(resource):
                raise ValueError(board_text('calendar.invalid_event'))
            cal = icalendar.Calendar()
            cal.add('prodid', '-//x-crm-ai//Calendar//RU')
            cal.add('version', '2.0')
            event = icalendar.Event()
            event.add('uid', resource[:-4] + '@x-crm-ai')
            cal.add_component(event)
        for key, value in {'summary': title, 'dtstart': a, 'dtend': b, 'location': location,
                           'description': description, 'dtstamp': datetime.now(timezone.utc)}.items():
            event.pop(key, None)
            event.add(key, value)
        event.pop('duration', None)
        headers = {'Content-Type': 'text/calendar; charset=utf-8', 'If-Match': etag} if etag else {
            'Content-Type': 'text/calendar; charset=utf-8', 'If-None-Match': '*'}
        response = self.request('PUT', self.collection(m) + resource, content=cal.to_ical(), headers=headers)
        return {'id': resource, 'etag': response.headers.get('etag', ''), 'title': title}

    def delete(self, m, resource, etag, *, single_only=False):
        if not RESOURCE.fullmatch(resource) or not etag:
            raise ValueError(board_text('calendar.revision_required'))
        if single_only:
            response = self.request('GET', self.collection(m) + resource)
            if response.headers.get('etag') != etag:
                raise ValueError(board_text('calendar.conflict'))
            events = icalendar.Calendar.from_ical(response.content).walk('VEVENT')
            if len(events) != 1 or 'RRULE' in events[0] or 'RECURRENCE-ID' in events[0]:
                raise ValueError(board_text('calendar.edit_series_on_phone'))
        self.request('DELETE', self.collection(m) + resource, headers={'If-Match': etag})
