#!/usr/bin/env python3
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from aliyunsdkcore.client import AcsClient
from aliyunsdkalidns.request.v20150109.AddDomainRecordRequest import AddDomainRecordRequest
from aliyunsdkalidns.request.v20150109.DeleteDomainRecordRequest import DeleteDomainRecordRequest
from aliyunsdkalidns.request.v20150109.DescribeDomainRecordsRequest import DescribeDomainRecordsRequest

BASE = Path('/home/meshoperator/.local/state/token-secondary/acme')
STATE = BASE / 'state' / 'dns'
ZONE = 'gateway.invalid'
DOMAIN = 'token.gateway.invalid'
RR = '_acme-challenge.token'
FQDN = RR + '.' + ZONE
TTL = 600
PUBLIC_RESOLVERS = ('192.0.2.151', '192.0.2.152')

class SafeFailure(Exception):
    pass

def make_client():
    # Use the same guarded, in-process SDK loader as the read-only observer.
    # Do not export the credentials to the process environment or dig.
    import importlib.util
    filename = Path(__file__).resolve().parents[3] / 'uptime-traffic/status.py'
    spec = importlib.util.spec_from_file_location("snapshot_reader", filename)
    reader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reader)
    access_id, access_secret = reader._read_access_keys()
    return AcsClient(access_id, access_secret, 'cn-example')

def api(client, request):
    try:
        raw = client.do_action_with_exception(request)
        return json.loads(raw)
    except Exception as exc:
        code = None
        getter = getattr(exc, 'get_error_code', None)
        if callable(getter):
            try:
                code = getter()
            except Exception:
                pass
        suffix = f' ({code})' if code else ''
        raise SafeFailure(f'AliDNS {request.get_action_name()} failed: {type(exc).__name__}{suffix}') from None

def rows(client):
    result = []
    for page in range(1, 21):
        request = DescribeDomainRecordsRequest()
        request.set_DomainName(ZONE)
        request.set_RRKeyWord(RR)
        request.set_Type('TXT')
        request.set_PageNumber(page)
        request.set_PageSize(500)
        data = api(client, request)
        records = data.get('DomainRecords', {}).get('Record', [])
        result.extend(r for r in records if r.get('RR') == RR and r.get('Type') == 'TXT')
        total = int(data.get('TotalCount', 0))
        if page * 500 >= total or not records:
            break
    return result

def state_path(validation):
    token_hash = hashlib.sha256((DOMAIN + '\0' + validation).encode()).hexdigest()
    return STATE / (token_hash + '.json')

def save_state(path, data):
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix='.pending-', dir=STATE)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass

def dig(rrtype, name, server=None):
    command = ['/usr/bin/dig', '+time=3', '+tries=1', '+short', rrtype, name]
    if server:
        command.append('@' + server)
    result = subprocess.run(command, capture_output=True, text=True, timeout=5, check=False,
                            env={'PATH': '/usr/bin:/bin', 'LANG': 'C'})
    if result.returncode:
        raise SafeFailure('DNS lookup did not complete')
    values = []
    for line in result.stdout.splitlines():
        value = line.strip()
        if rrtype == 'TXT' and value.startswith('"') and value.endswith('"'):
            value = value[1:-1]
        if value:
            values.append(value)
    return values

def nameservers():
    return sorted({value.rstrip('.').lower() for value in dig('NS', ZONE)})

def read_dns(server):
    return set(dig('TXT', FQDN, server))

def visible_everywhere(validation):
    try:
        authoritative = nameservers()
        if not authoritative:
            return False
        servers = authoritative + list(PUBLIC_RESOLVERS)
        return all(validation in read_dns(server) for server in servers)
    except Exception:
        return False

def wait_for_dns(validation):
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        if visible_everywhere(validation):
            return
        time.sleep(10)
    raise SafeFailure('TXT challenge did not reach every authoritative server and both public resolvers within 600 seconds')

def wait_until_absent(validation):
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        try:
            authoritative = nameservers()
            servers = authoritative + list(PUBLIC_RESOLVERS)
            if len(authoritative) >= 2 and all(validation not in read_dns(server) for server in servers):
                return
        except Exception:
            pass
        time.sleep(10)
    raise SafeFailure('deleted TXT challenge remained visible on an authoritative server or public resolver for 600 seconds')

def delete_owned(client, data):
    if not data.get('created'):
        return
    record_id = str(data.get('record_id', ''))
    match = next((r for r in rows(client) if str(r.get('RecordId')) == record_id), None)
    if match is None:
        return
    if match.get('RR') != RR or match.get('Type') != 'TXT' or match.get('Value') != data.get('validation'):
        raise SafeFailure('owned TXT record no longer matches its saved RR, type, and value; it was left untouched')
    request = DeleteDomainRecordRequest()
    request.set_RecordId(record_id)
    api(client, request)
    if any(str(r.get('RecordId')) == record_id for r in rows(client)):
        raise SafeFailure('AliDNS still reports the owned TXT record after deletion')
    wait_until_absent(str(data.get('validation', '')))

def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ('auth', 'cleanup'):
        raise SafeFailure('invalid hook mode')
    if os.environ.get('CERTBOT_DOMAIN') != DOMAIN:
        raise SafeFailure('hook domain is outside the authorized token candidate')
    validation = os.environ.get('CERTBOT_VALIDATION', '')
    if not validation or any(ch.isspace() for ch in validation):
        raise SafeFailure('ACME validation value is missing or malformed')
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(STATE, 0o700)
    path = state_path(validation)
    with open(STATE / '.lock', 'a', encoding='utf-8') as lock:
        os.chmod(STATE / '.lock', 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        client = make_client()
        if sys.argv[1] == 'auth':
            saved = None
            if path.exists():
                with path.open(encoding='utf-8') as stream:
                    saved = json.load(stream)
            if saved is None:
                current = rows(client)
                matches = [r for r in current if r.get('Value') == validation]
                if matches:
                    if any(r.get('Status') not in (None, 'ENABLE') for r in matches):
                        raise SafeFailure('an exact matching TXT record is disabled; it was left untouched')
                    data = {'domain': DOMAIN, 'rr': RR, 'type': 'TXT', 'validation': validation, 'ttl': None, 'created': False, 'record_id': str(matches[0].get('RecordId'))}
                else:
                    request = AddDomainRecordRequest()
                    request.set_DomainName(ZONE)
                    request.set_RR(RR)
                    request.set_Type('TXT')
                    request.set_Value(validation)
                    request.set_TTL(TTL)
                    result = api(client, request)
                    record_id = result.get('RecordId')
                    if not record_id:
                        raise SafeFailure('AliDNS add response omitted a record identifier; no record will be deleted automatically')
                    data = {'domain': DOMAIN, 'rr': RR, 'type': 'TXT', 'validation': validation, 'ttl': TTL, 'created': True, 'record_id': str(record_id)}
                    print(f'created temporary TXT record id={record_id} rr={RR} type=TXT ttl={TTL}')
                save_state(path, data)
            else:
                data = saved
                if data.get('validation') != validation or data.get('domain') != DOMAIN or data.get('rr') != RR:
                    raise SafeFailure('saved challenge state does not match this request')
            if not any(r.get('Value') == validation and str(r.get('RecordId')) == str(data.get('record_id')) for r in rows(client)):
                raise SafeFailure('AliDNS does not report the exact challenge record after authorization')
            try:
                wait_for_dns(validation)
            except SafeFailure:
                delete_owned(client, data)
                path.unlink(missing_ok=True)
                raise
            print('ACME DNS challenge is visible on all authoritative servers and both public resolvers')
        else:
            if not path.exists():
                print('No saved owned challenge state; no DNS record was changed')
                return
            with path.open(encoding='utf-8') as stream:
                data = json.load(stream)
            if data.get('validation') != validation or data.get('domain') != DOMAIN or data.get('rr') != RR or data.get('type') != 'TXT':
                raise SafeFailure('saved challenge state does not match cleanup request')
            delete_owned(client, data)
            path.unlink(missing_ok=True)
            if data.get('created'):
                print('Only the TXT record created by this ACME attempt was removed')
            else:
                print('Pre-existing TXT record was preserved')

if __name__ == '__main__':
    try:
        main()
    except SafeFailure as exc:
        print(f'ACME DNS hook stopped safely: {exc}', file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f'ACME DNS hook failed safely: {type(exc).__name__}', file=sys.stderr)
        sys.exit(1)
