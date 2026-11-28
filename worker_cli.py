"""Codex adapter: claim a persisted request, generate using the authorized image
tool in Codex, then import the actual output. No private API or desktop UI calls."""
import argparse,json
from pathlib import Path
from core import Workbench

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--data',default=str(Path(__file__).resolve().parent/'data'));subs=parser.add_subparsers(dest='command',required=True)
    subs.add_parser('list');claim=subs.add_parser('claim');claim.add_argument('--job');done=subs.add_parser('complete');done.add_argument('job');done.add_argument('--path',required=True);fail=subs.add_parser('fail');fail.add_argument('job');fail.add_argument('--reason',required=True)
    args=parser.parse_args();app=Workbench(args.data)
    if args.command=='list':result=[{k:j.get(k) for k in ['id','person','effect','status','created','error']} for j in app.store.read()['jobs'] if j['kind']=='generate']
    elif args.command=='claim':result=app.claim(args.job)
    elif args.command=='complete':result={'candidate':app.complete(args.job,args.path)}
    else:app.fail(args.job,args.reason);result={'ok':True}
    print(json.dumps(result,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
