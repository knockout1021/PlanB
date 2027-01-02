(()=>{
const box=document.createElement("div");
box.innerHTML='<section class="panel"><b>Next trade</b><div id="nx" style="font-size:20px;font-weight:700;margin:6px 0">Checking…</div><div class="sub" id="nxwhy"></div><div id="odds" style="margin-top:8px;font-weight:700"></div></section><section class="panel"><b>Recovery signal</b><div id="cur" style="margin:6px 0">Loading…</div><div class="actions" id="pick"></div><div class="sub" id="how" style="margin-top:8px">Even/Odd trades. Normal trades need 60%. This setting controls the recovery threshold after a loss. Recovery has no step limit and no break.</div></section><section class="panel"><b>Status log</b><div class="sub">Signal checks made by this page while it is open, using the bot\'s rule. Not the bot\'s own log.</div><div id="lg" style="max-height:220px;overflow:auto;font-size:13px;margin-top:8px"></div></section>';
document.querySelector(".stats").before(...box.children);
const el=id=>document.getElementById(id);
const clock=ms=>new Date(ms).toLocaleTimeString([],{hour:"2-digit",minute:"2-digit",second:"2-digit"});
let sig=null,last=null,min=60;
el("how").insertAdjacentHTML("beforebegin",'<input id="pw" type="password" placeholder="Password" autocomplete="current-password" style="width:100%;margin-top:10px;padding:10px;border-radius:9px;border:1px solid #343d50;background:#0b0d13;color:#eef0f6">');
const LEVELS=[60,63,66,70];
for(const v of LEVELS){
  const b=document.createElement("button");b.className="period";b.textContent=v+"%+";
  b.onclick=async()=>{
    const password=el("pw").value;
    if(!password){el("how").textContent="Type the password first, then tap "+v+"%+.";return;}
    el("how").textContent="Sending "+v+"%…";
    try{
      const r=await fetch("/api/signal",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({password,signal:v})}),d=await r.json();
      if(!r.ok)throw new Error(d.error||("HTTP "+r.status));
      el("pw").value="";
      el("how").textContent="Recovery threshold accepted. Altare should use "+v+"% for recovery trades after the workflow finishes.";
      for(const s of [40,90,180,300])setTimeout(loadMin,s*1000);
    }catch(e){el("how").textContent="Not changed: "+e.message;}
  };
  el("pick").append(b);
}
async function loadMin(){
  try{
    const r=await fetch("https://raw.githubusercontent.com/knockout1021/PlanB/dashboard-data/setting.json?t="+Date.now(),{cache:"no-store"});
    if(!r.ok)throw new Error();
    const setting=await r.json();
    min=LEVELS.includes(Number(setting.recovery))?Number(setting.recovery):60;
    el("cur").textContent="Bot is set to "+min+"% or higher";
    [...el("pick").children].forEach((b,i)=>b.classList.toggle("active",LEVELS[i]===min));
    draw();
  }catch(e){el("cur").textContent="Could not read the current setting.";}
}
const log=text=>{const d=document.createElement("div");d.textContent=clock(Date.now())+"  "+text;el("lg").prepend(d);while(el("lg").children.length>200)el("lg").lastChild.remove();};
// Normal trades need 60%; the selected recovery threshold applies after a loss.
function plan(){
  const rec=!!last&&last.lost>0;
  return {rec,need:rec?min:60,due:last?last.time*1000+1000:0};
}
// The bot's stake rule: win back the money lost plus one normal win (about 95% payout).
const nextStake=lost=>Math.ceil((lost+0.33)/0.954*100-1e-6)/100;
function draw(){
  if(!last){el("nx").textContent="Waiting for trade data…";return;}
  const p=plan(),left=Math.ceil((p.due-Date.now())/1000);
  const risk=!p.rec?"$0.35":(last.more?"more than $":"about $")+nextStake(last.lost).toFixed(2);
  el("odds").textContent="Chance of losing this trade: 50% (1 in 2). At risk: "+risk+". A higher signal does not lower this chance.";
  el("nx").textContent=left>0?"Not before "+clock(p.due)+" (in "+Math.floor(left/60)+"m "+String(left%60).padStart(2,"0")+"s)":sig&&sig.conf>=p.need?"Due now: signal is high enough":"Waiting for a signal of "+p.need+"% or higher";
  el("nxwhy").textContent=(p.rec?"Winning back $"+last.lost.toFixed(2)+(last.more?" or more":"")+". ":"")+"Needs "+p.need+"% or higher. Last trade: "+clock(last.time*1000)+".";
}
async function loadLast(){
  try{
    for(const period of ["daily","weekly"]){
      const r=await fetch("/api/refresh?period="+period,{cache:"no-store"}),d=await r.json();
      if(!r.ok)throw new Error(d.error||("HTTP "+r.status));
      const t=d.latest_trade||(d.trades||[]).reduce((a,b)=>!a||Number(b.time)>Number(a.time)?b:a,null);
      if(!t)continue;
      // Money lost since the last win, from the newest trades.
      const rows=(d.trades||[t]).slice().sort((a,b)=>Number(b.time)-Number(a.time));
      let lost=0,n=0;
      while(n<rows.length&&Number(rows[n].profit)<0)lost-=Number(rows[n++].profit);
      const next={time:Number(t.time),profit:Number(t.profit),lost:Math.round(lost*100)/100,more:n>0&&n===rows.length};
      if(last&&next.time>last.time){log("New trade: "+(next.profit>0?"won":"lost")+" "+next.profit.toFixed(2));document.getElementById("refresh").click();}
      last=next;break;
    }
  }catch(e){log("Could not read trades: "+e.message);}
  draw();
}
function best(prices,pip){
  const digits=prices.map(p=>Number(Number(p).toFixed(pip).slice(-1)));
  let b=null;
  for(const w of [30,50,75,100]){
    const s=digits.slice(-w);if(s.length<w)continue;
    const evens=s.filter(d=>d%2===0).length;
    const conf=100*Math.max(evens,w-evens)/w;
    if(!b||conf>=b.conf)b={conf,side:evens*2>=w?"Odd":"Even"};
  }
  return b;
}
function read(){
  return new Promise((ok,no)=>{
    const ws=new WebSocket("wss://api.derivws.com/trading/v1/options/ws/public");
    const timer=setTimeout(()=>{ws.close();no(new Error("timed out"));},8000);
    ws.onopen=()=>ws.send(JSON.stringify({ticks_history:"R_75",count:100,end:"latest",style:"ticks"}));
    ws.onerror=()=>{clearTimeout(timer);no(new Error("no connection"));};
    ws.onmessage=e=>{clearTimeout(timer);ws.close();const r=JSON.parse(e.data);r.error?no(new Error(r.error.message)):ok(best(r.history.prices,r.pip_size));};
  });
}
async function check(){
  try{
    sig=await read();
    const p=plan(),s="best "+sig.conf.toFixed(1)+"% (buy "+sig.side+")";
    if(sig.conf<p.need)log("No signal: "+s+", needs "+p.need+"%"+(p.rec?" to recover":""));
    else log("Signal found: "+s+(Date.now()<p.due?", but resting until "+clock(p.due):", bot can trade"));
  }catch(e){sig=null;log("Could not check the signal: "+e.message);}
  draw();
}
loadMin().then(loadLast).then(check);
setInterval(loadMin,60000);
setInterval(check,10000);setInterval(loadLast,60000);setInterval(draw,1000);
})();
(()=>{
const u="https://cdn.jsdelivr.net/npm/@fluentui/svg-icons@1.1.348/icons/";
const tile=(n,c)=>'<span class="ico" style="background:'+c+'"><img src="'+u+n+'.svg" alt=""></span>';
const pc=["This PC","desktop_48_filled","#2b88d8"],bin=["Recycle Bin","delete_48_filled","#7a8794"],files=["Files","folder_48_filled","#d99a00"],web=["Browser","globe_48_filled","#0f8f8a"];
const first=document.getElementById("icon"),app=document.getElementById("app");
if(!first||!app)return;
for(const [name,n,c] of [pc,bin,files,web]){
  const d=document.createElement("div");d.className="deco";d.innerHTML=tile(n,c)+name;first.before(d);
}
for(const [name,n,c] of [["Search","search_48_filled","#505a66"],files,web,["Settings","settings_48_filled","#606b78"]]){
  const b=document.createElement("button");b.setAttribute("aria-label",name);b.title=name;b.innerHTML=tile(n,c);app.before(b);
}
const s=document.createElement("style");
s.textContent="#icon,.deco{display:grid;justify-items:center;gap:4px;width:88px;margin:10px 8px;color:#fff;text-shadow:0 1px 3px #000;font-size:12px}#task{padding-right:70px;gap:2px}";
document.head.append(s);
})();
