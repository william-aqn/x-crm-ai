export const cadProgram = String.raw`import json, os, sys, subprocess, threading, tomllib
from pathlib import Path

def main():
    directory = Path(sys.argv[2]).resolve()
    mode = sys.argv[1]
    cfg = tomllib.loads((Path(os.environ.get('CODEX_HOME', str(Path.home()/'.codex')))/'config.toml').read_text('utf-8-sig'))['mcp_servers']['autocad']
    if not cfg.get('enabled', True):
        return 1
    proc = subprocess.Popen([cfg['command'],*cfg.get('args',[])],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,encoding='utf-8',env={**os.environ,**cfg.get('env',{})},
        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    timer = threading.Timer(80, proc.kill)
    timer.start()
    serial = 0
    def send(payload):
        proc.stdin.write(json.dumps({'jsonrpc':'2.0',**payload})+'\n')
        proc.stdin.flush()
    def rpc(method,params):
        nonlocal serial
        serial += 1
        send({'id':serial,'method':method,'params':params})
        for line in proc.stdout:
            row=json.loads(line)
            if row.get('id') == serial:
                if 'result' not in row: raise RuntimeError()
                return row['result']
        raise RuntimeError()
    def tool(tool_name,**arguments):
        val=rpc('tools/call',{'name':tool_name,'arguments':arguments})
        if val.get('isError'): raise RuntimeError()
        data=val.get('structuredContent')
        if isinstance(data,dict):
            return data
        return json.loads(val['content'][0]['text']) if val['content'][0]['text'].startswith('{') else {}
    try:
        rpc('initialize',{'protocolVersion':'2025-03-26','capabilities':{},'clientInfo':{'name':'topclimat-workstation','version':'1'}})
        send({'method':'notifications/initialized'})
        tool('acad_status',start_if_needed=False)
        if mode == 'probe': return 0
        if mode == 'test':
            drawing=tool('new_drawing')['name']
            try:
                tool('draw_line',name=drawing,start=[0,0],end=[100,100])
                tool('plot_pdf',name=drawing,path=str(directory/'drawing.pdf'))
            finally:
                tool('close_document',name=drawing,discard_changes=True)
        elif mode == 'plot':
            file=Path(sys.argv[3]).resolve()
            # AutoCAD reads a DWG-format template into a new, disposable document.
            # The MCP owns this tab and can close it without touching an operator's drawing.
            drawing=tool('new_drawing',template=str(file))['name']
            try:
                tool('plot_pdf',name=drawing,path=str(directory/'drawing.pdf'))
            finally:
                tool('close_document',name=drawing,discard_changes=True)
        return 0
    finally:
        timer.cancel()
        proc.stdin.close()
        try: proc.wait(timeout=3)
        except subprocess.TimeoutExpired: proc.kill()

try: sys.exit(main())
except Exception: sys.exit(1)
`;

