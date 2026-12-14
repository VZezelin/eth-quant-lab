import "server-only";
import {Sandbox} from "@vercel/sandbox";
import {unstable_cache} from "next/cache";
import {readFile,readdir} from "node:fs/promises";
import path from "node:path";

export function batchReady(){return process.env.LAB_BATCH_ENABLED==="1"}
const region="fra1";
const ledger="research-ledger";
const market="market-history";

export const savedState=unstable_cache(async()=>{
  if(!batchReady())return null;
  let vm;
  try{
    vm=await Sandbox.create({region,persistent:false,timeout:30000,resources:{vcpus:1},mounts:{"/ledger":{drive:ledger,mode:"snapshot"}}});
    const bytes=await vm.readFileToBuffer({path:"/ledger/state/dashboard.json"});
    if(!bytes)return null;
    const d=JSON.parse(bytes.toString("utf8"));
    return d.schema===1 ? d : null;
  }finally{if(vm)await vm.stop().catch(()=>{})}
},["ethlab-persisted-state-v1"],{revalidate:21600,tags:["ethlab-checkpoint"]});

async function packagedWorker(){
  const root=process.cwd(),python="worker/ethlab";
  const names=(await readdir(path.join(root,python))).filter(n=>n.endsWith(".py")||n==="flow_20261212.jsonl");
  const files=[...names.map(n=>python+"/"+n),"ops/ledger.sh","worker/requirements.txt"];
  return Promise.all(files.map(async name=>({path:"/vercel/lab/"+name,content:await readFile(path.join(root,name))})));
}
export async function dailyPass(billing=null){
  if(!batchReady())throw Error("Runtime unavailable");
  let vm;
  try{
    const options={region,persistent:false,resources:{vcpus:1},timeout:240000,
      mounts:{"/data":{drive:market,mode:"read-write"},"/ledger":{drive:ledger,mode:"read-write"}}};
    const source=process.env.LAB_RUNTIME_SNAPSHOT;
    if(source){
      try{vm=await Sandbox.create({...options,source:{type:"snapshot",snapshotId:source}})}
      catch(err){
        // A conflicting drive writer or a provider quota allowance must not trigger a second VM.
        const status=err?.status??err?.statusCode??err?.response?.status;
        if(status!==404&&status!==410&&!/snapshot.*(expired|not found|deleted)/i.test(err?.message||""))throw err;
      }
    }
    const cold=!vm;
    if(cold)vm=await Sandbox.create(options);
    const dirs=await vm.runCommand("mkdir",["-p","/vercel/lab/worker/ethlab","/vercel/lab/ops"]);
    if(dirs.exitCode!==0)throw Error("Workspace unavailable");
    await vm.writeFiles(await packagedWorker());
    if(cold){
      const pg=await vm.runCommand({cmd:"/bin/sh",args:["-ec","apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq postgresql-18 >/tmp/eth-apt.log"],sudo:true});
      if(pg.exitCode!==0)throw Error("PostgreSQL runtime unavailable");
      const py=await vm.runCommand({cmd:"/bin/sh",args:["-ec","uv venv --python 3.11 /vercel/lab-runtime && uv pip install --python /vercel/lab-runtime/bin/python -r /vercel/lab/worker/requirements.txt"]});
      if(py.exitCode!==0)throw Error("Python runtime unavailable");
    }
    const run=await vm.runCommand({cmd:"/bin/sh",args:["-ec",
      'cd /vercel/lab; sh ops/ledger.sh start; trap "sh ops/ledger.sh stop >/dev/null" EXIT; /vercel/lab-runtime/bin/python -m ethlab.batch'],
      env:{...(billing?{LAB_COST_OBSERVATION:JSON.stringify(billing)}:{}),DATABASE_URL:"postgresql:///ethlab?host=/tmp/ethlab-socket",PYTHONPATH:"/vercel/lab/worker",OPENBLAS_NUM_THREADS:"1",OMP_NUM_THREADS:"1",
           ...(process.env.TELEGRAM_BOT_TOKEN&&process.env.TELEGRAM_CHAT_ID?{TELEGRAM_BOT_TOKEN:process.env.TELEGRAM_BOT_TOKEN,TELEGRAM_CHAT_ID:process.env.TELEGRAM_CHAT_ID}:{})}});
    if(run.exitCode!==0)throw Error("Research process exited "+run.exitCode);
    return {completed:true};
  }finally{if(vm)await vm.stop().catch(()=>{})}
}

export async function scheduleControl(data){
  if(!batchReady())return {ok:false,status:503};
  let vm;
  try{
    vm=await Sandbox.create({region,persistent:false,timeout:30000,resources:{vcpus:1},mounts:{"/ledger":{drive:ledger,mode:"read-write"}}});
    const dir=await vm.runCommand("mkdir",["-p","/vercel/lab/worker/ethlab","/vercel/lab/ops"]);
    if(dir.exitCode!==0)return {ok:false,status:503};
    const names=["ops/control_file.py","worker/ethlab/config.py","worker/ethlab/__init__.py"];
    await vm.writeFiles(await Promise.all(names.map(async n=>({path:"/vercel/lab/"+n,content:await readFile(path.join(process.cwd(),n))}))));
    const r=await vm.runCommand({cmd:"python3",args:["/vercel/lab/ops/control_file.py",JSON.stringify(data)],env:{PYTHONPATH:"/vercel/lab/worker"}});
    return {ok:r.exitCode===0,status:r.exitCode===0?200:r.exitCode===2?400:503};
  }catch{return {ok:false,status:409}}
  finally{if(vm)await vm.stop().catch(()=>{})}
}
