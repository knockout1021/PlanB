let lastRefreshAt=0;
function sendJson(res,status,body){res.statusCode=status;res.setHeader("Content-Type","application/json; charset=utf-8");res.setHeader("Cache-Control","no-store");return res.end(JSON.stringify(body));}
function waitForSocket(ws,eventName,timeoutMs=12000){return new Promise((resolve,reject)=>{const timer=setTimeout(()=>reject(new Error("Deriv WebSocket connection timed out.")),timeoutMs);ws.addEventListener(eventName,e=>{clearTimeout(timer);resolve(e);},{once:true});ws.addEventListener("error",()=>{clearTimeout(timer);reject(new Error("Could not connect to Deriv WebSocket."));},{once:true});});}
async function readDerivDemo(period){
 const periods={daily:1,weekly:7,monthly:30,yearly:365},days=periods[period]||7;
 const token=(process.env.DERIV_TOKEN||"").trim(),appId=(process.env.DERIV_APP_ID||"").trim();
 if(!token||!appId){const e=new Error("Deriv credentials are missing from Vercel Production Environment Variables.");e.statusCode=503;throw e;}
 const base="https://api.derivws.com",headers={Authorization:"Bearer "+token,"Deriv-App-ID":appId,Accept:"application/json"};
 const ar=await fetch(base+"/trading/v1/options/accounts",{headers,signal:AbortSignal.timeout(15000)}),ap=await ar.json().catch(()=>({}));
 if(!ar.ok)throw new Error("Deriv account lookup failed (HTTP "+ar.status+").");
 function findAccounts(v,out=[]){if(Array.isArray(v))v.forEach(x=>findAccounts(x,out));else if(v&&typeof v==="object"){if(v.account_id&&(v.account_type||v.type||v.is_demo!==undefined))out.push(v);Object.values(v).forEach(x=>findAccounts(x,out));}return out;}
 const demos=findAccounts(ap).filter(a=>a.is_demo===true||["demo","virtual"].includes(String(a.account_type||a.type||"").toLowerCase())||String(a.account_type||a.type||"").toLowerCase().startsWith("demo"));
 if(!demos.length)throw new Error("Deriv did not return a demo account. No trade was placed.");
 const accountId=String(demos[0].account_id);
 const or=await fetch(base+"/trading/v1/options/accounts/"+encodeURIComponent(accountId)+"/otp",{method:"POST",headers,signal:AbortSignal.timeout(15000)}),op=await or.json().catch(()=>({}));
 if(!or.ok)throw new Error("Deriv demo session request failed (HTTP "+or.status+").");
 const wsUrl=op?.data?.url;if(!wsUrl||!wsUrl.startsWith("wss://api.derivws.com/trading/v1/options/ws/demo?"))throw new Error("Deriv did not return a demo-scoped WebSocket URL. Safety stop.");
 if(typeof WebSocket==="undefined")throw new Error("This Vercel runtime does not provide WebSocket support.");
 const ws=new WebSocket(wsUrl);await waitForSocket(ws,"open");let nextId=1;
 function request(payload,type){return new Promise((resolve,reject)=>{const req_id=nextId++,timer=setTimeout(()=>{ws.removeEventListener("message",onMessage);reject(new Error("Timed out waiting for Deriv "+type+"."));},15000);
 function onMessage(event){let d;try{d=JSON.parse(event.data);}catch{return;}if(d.req_id!==req_id)return;clearTimeout(timer);ws.removeEventListener("message",onMessage);if(d.error)reject(new Error(d.error.message||"Deriv API error."));else if(d.msg_type===type)resolve(d);else reject(new Error("Unexpected Deriv response: "+d.msg_type));}
 ws.addEventListener("message",onMessage);ws.send(JSON.stringify({...payload,req_id}));});}
 try{
  const now=Math.floor(Date.now()/1000),from=now-days*86400;
  const [br,first]=await Promise.all([request({balance:1},"balance"),request({profit_table:1,description:1,date_from:String(from),date_to:String(now),limit:500,offset:0,sort:"DESC"},"profit_table")]);
  const allRows=[...(first.profit_table?.transactions||[])];let offset=allRows.length,batch=allRows,pages=1;
  while(batch.length===500&&pages<25){const page=await request({profit_table:1,description:1,date_from:String(from),date_to:String(now),limit:500,offset,sort:"DESC"},"profit_table");batch=page.profit_table?.transactions||[];allRows.push(...batch);offset+=batch.length;pages++;}
  const trades=allRows.map(t=>({contract_id:t.contract_id,market:t.underlying_symbol||t.underlying||t.shortcode||"Unknown",contract_type:t.contract_type||t.contract_category||"",time:t.sell_time||t.exit_tick_time||t.transaction_time||null,buy_price:t.buy_price??null,sell_price:t.sell_price??null,profit:t.profit==null&&t.buy_price!=null&&t.sell_price!=null?Number((Number(t.sell_price)-Number(t.buy_price)).toFixed(2)):(t.profit??null)}));
  const balance=br.balance||{};
  return {period,period_days:days,account_id:accountId,current_balance:balance.balance??null,currency:balance.currency||"USD",trades,trade_count:trades.length,range_start:from,range_end:now,checked_at:now,pagination_complete:batch.length<500,status:batch.length===500?"Loaded "+trades.length+" trades; the retrieval limit was reached.":(trades.length?"Loaded all settled trades for the selected period.":"No settled trades found for the selected period.")};
 }finally{try{ws.close();}catch{}}
}
module.exports=async function handler(req,res){
 const allowed="https://planb-trades.vercel.app",origin=req.headers.origin||"";res.setHeader("Vary","Origin");
 if(origin&&origin!==allowed)return sendJson(res,403,{error:"Origin not allowed."});
 res.setHeader("Access-Control-Allow-Origin",allowed);res.setHeader("Access-Control-Allow-Methods","GET, POST, OPTIONS");res.setHeader("Access-Control-Allow-Headers","Content-Type");
 if(req.method==="OPTIONS"){res.statusCode=204;return res.end();}
 if(req.method!=="GET"&&req.method!=="POST")return sendJson(res,405,{error:"Method not allowed."});
 const raw=(req.query&&req.query.period)||"weekly",period=String(raw).toLowerCase();
 if(!["daily","weekly","monthly","yearly"].includes(period))return sendJson(res,400,{error:"Choose daily, weekly, monthly, or yearly."});
 if(req.method==="POST"&&Date.now()-lastRefreshAt<4000)return sendJson(res,429,{error:"Please wait a few seconds before refreshing again."});
 try{const data=await readDerivDemo(period);lastRefreshAt=Date.now();return sendJson(res,200,data);}catch(e){return sendJson(res,e.statusCode||502,{error:e.message||"Deriv refresh failed."});}
};