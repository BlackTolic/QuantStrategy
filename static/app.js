
// ============ 粒子背景 ============
const cv=document.getElementById("particlesCanvas"),ctx=cv.getContext("2d");
let W,H,pts=[];
function resizeCanvas(){W=cv.width=window.innerWidth;H=cv.height=window.innerHeight}
resizeCanvas();window.addEventListener("resize",resizeCanvas);
for(let i=0;i<60;i++)pts.push({x:Math.random()*W,y:Math.random()*H,vx:(Math.random()-.5)*.4,vy:(Math.random()-.5)*.4,r:1.5});
(function anim(){
  ctx.clearRect(0,0,W,H);
  pts.forEach(p=>{p.x+=p.vx;p.y+=p.vy;if(p.x<0||p.x>W)p.vx*=-1;if(p.y<0||p.y>H)p.vy*=-1;ctx.beginPath();ctx.arc(p.x,p.y,p.r,0,Math.PI*2);ctx.fillStyle="rgba(0,229,255,.1)";ctx.fill()});
  for(let i=0;i<pts.length;i++)for(let j=i+1;j<pts.length;j++){const dx=pts[i].x-pts[j].x,dy=pts[i].y-pts[j].y,d=Math.sqrt(dx*dx+dy*dy);if(d<150){ctx.beginPath();ctx.moveTo(pts[i].x,pts[i].y);ctx.lineTo(pts[j].x,pts[j].y);ctx.strokeStyle="rgba(0,229,255,"+(.03*(1-d/150))+")";ctx.stroke()}}
  requestAnimationFrame(anim)
})();

// ============ 工具函数 ============
function fmt(n,dec){dec=dec||2;return Number(n).toFixed(dec)}
function fmtMoney(n){return Number(n).toLocaleString("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:2})}
function chgClass(v){return v>0?"up":v<0?"down":""}
function chgSign(v){return v>0?"+"+fmt(v):fmt(v)}
function showToast(msg,isErr){var t=document.createElement("div");t.className="toast"+(isErr?" error":"");t.textContent=msg;document.body.appendChild(t);setTimeout(function(){t.remove()},3000)}
function showModal(title,bodyHtml,onSave){
  var ov=document.getElementById("modalOverlay"),mb=document.getElementById("modalBox");
  mb.innerHTML='<h3>'+title+'</h3>'+bodyHtml+'<div class="btn-row"><button class="btn btn-outline btn-sm" onclick="closeModal()">取消</button><button class="btn btn-glow btn-sm" id="modalSaveBtn">确认</button></div>';
  ov.classList.add("show");
  document.getElementById("modalSaveBtn").onclick=function(){var rs=onSave();if(rs!==false)closeModal()}
}
function closeModal(){document.getElementById("modalOverlay").classList.remove("show")}
function animateNum(id,target){var el=document.getElementById(id);if(!el)return;var c=0,inc=Math.max(1,Math.floor(target/40));var t=setInterval(function(){c+=inc;if(c>=target){el.textContent=target.toLocaleString();clearInterval(t)}else el.textContent=c.toLocaleString()},25)}

// ============ 时钟 ============
setInterval(function(){var n=new Date();document.getElementById("liveClock").textContent=n.toLocaleTimeString("zh-CN",{hour12:false})},1000);

// ============ API 通用请求 ============
async function api(url,opts){
  opts=opts||{};
  try{var r=await fetch(url,{headers:{"Content-Type":"application/json"},...opts});return await r.json()}
  catch(e){showToast("网络请求失败: "+e.message,true);return{success:false}}
}

// ============ 首页仪表盘 ============
async function loadDashboard(){
  var ct=document.getElementById("pageContent");
  ct.innerHTML='<div class="loading">加载市场数据中...</div>';
  var ov=await api("/api/market/overview");
  if(!ov.success){ct.innerHTML='<div class="panel" style="padding:2rem;text-align:center">&#9888; 数据加载失败: '+ov.error+'</div>';return}
  var d=ov.data;
  document.getElementById("updateTime").textContent=d.update_time;
  var upPct=d.total_stocks>0?fmt(d.up_count/d.total_stocks*100,1):"0";
  ct.innerHTML=
    '<div class="stat-row">'+
      '<div class="stat-card"><div class="stat-label">覆盖标的</div><div class="stat-value cyan" id="cntStocks">0</div><div class="stat-change">A股全市场</div></div>'+
      '<div class="stat-card"><div class="stat-label">上涨 / 下跌</div><div class="stat-value green">'+d.up_count+' <span style="font-size:.5em;color:var(--text-dim)">/</span> <span style="color:var(--neon-pink)">'+d.down_count+'</span></div><div class="stat-change up">上涨占比 '+upPct+'%</div></div>'+
      '<div class="stat-card"><div class="stat-label">平均市盈率</div><div class="stat-value amber">'+d.avg_pe+'</div><div class="stat-change">全市场 PE</div></div>'+
      '<div class="stat-card"><div class="stat-label">平均市净率</div><div class="stat-value pink">'+d.avg_pb+'</div><div class="stat-change">全市场 PB</div></div>'+
    '</div>'+
    '<div class="grid-2">'+
      '<div class="panel"><div class="panel-header"><span class="title">涨幅榜 Top 10</span><span class="info">'+d.update_time+'</span></div>'+
        '<div class="panel-body" style="padding:0;max-height:400px;overflow:auto"><table class="data-table">'+
          '<thead><tr><th>代码</th><th>名称</th><th>最新价</th><th>涨跌幅</th><th>成交额(万)</th><th>PE</th></tr></thead>'+
          '<tbody>'+((d.top_gainers||[]).slice(0,10).map(function(s){return '<tr><td class="code">'+(s.code||"")+'</td><td class="name">'+(s.name||"")+'</td><td>'+fmtMoney(s.price||0)+'</td><td class="'+chgClass(s.change_pct)+'">'+chgSign(s.change_pct)+'%</td><td>'+(s.amount?fmt(s.amount/10000,0):"-")+'</td><td>'+(s.pe?fmt(s.pe,1):"-")+'</td></tr>'}).join("")||'<tr><td colspan="6" style="text-align:center;color:var(--text-dim)">暂无数据</td></tr>')+'</tbody>'+
        '</table></div></div>'+
      '<div class="panel"><div class="panel-header"><span class="title">放量榜 Top 10</span><span class="info">成交量(手)</span></div>'+
        '<div class="panel-body" style="padding:0;max-height:400px;overflow:auto"><table class="data-table">'+
          '<thead><tr><th>代码</th><th>名称</th><th>最新价</th><th>涨跌幅</th><th>成交量(万手)</th><th>换手率</th></tr></thead>'+
          '<tbody>'+((d.top_volume||[]).slice(0,10).map(function(s){return '<tr><td class="code">'+(s.code||"")+'</td><td class="name">'+(s.name||"")+'</td><td>'+fmtMoney(s.price||0)+'</td><td class="'+chgClass(s.change_pct)+'">'+chgSign(s.change_pct)+'%</td><td>'+(s.volume?fmt(s.volume/10000,1):"-")+'</td><td>'+(s.turnover_rate?fmt(s.turnover_rate,2)+"%":"-")+'</td></tr>'}).join("")||'<tr><td colspan="6" style="text-align:center;color:var(--text-dim)">暂无数据</td></tr>')+'</tbody>'+
        '</table></div></div>'+
    '</div>'+
    '<div class="grid-3">'+
      '<div class="panel"><div class="panel-header"><span class="title">大盘走势</span><span class="info">沪深300 模拟</span></div><div class="panel-body chart-box" id="indexChart"><div class="loading">加载中...</div></div></div>'+
      '<div class="panel"><div class="panel-header"><span class="title">实时快讯</span><span class="info">NLP 情绪</span></div>'+
        '<div class="panel-body"><div class="news-ticker">'+
          '<div class="news-item"><span class="news-time">09:45</span><span class="news-tag bullish">看多</span><span>央行释放流动性信号，降准预期升温</span></div>'+
          '<div class="news-item"><span class="news-time">09:42</span><span class="news-tag neutral">中性</span><span>北向资金连续3日净流入，科技板块获青睐</span></div>'+
          '<div class="news-item"><span class="news-time">09:38</span><span class="news-tag bullish">看多</span><span>7月PMI超预期，制造业景气度回升</span></div>'+
          '<div class="news-item"><span class="news-time">09:35</span><span class="news-tag bearish">看空</span><span>某白马股业绩不及预期，盘中闪崩</span></div>'+
          '<div class="news-item"><span class="news-time">09:30</span><span class="news-tag bullish">看多</span><span>量化私募规模突破1.5万亿</span></div>'+
        '</div></div></div>'+
    '</div>';
  animateNum("cntStocks",d.total_stocks);
  loadIndexChart();
}

// ============ 大盘走势图 ============
async function loadIndexChart(){
  var bx=document.getElementById("indexChart");if(!bx)return;
  var r=await api("/api/market/index");
  if(!r.success||!r.data.chart_data){bx.innerHTML="<span style='color:var(--text-dim)'>暂无数据</span>";return}
  drawSingleLineChart(bx,r.data,{color:"#00e5ff",label:r.data.name,valuePrefix:"",showChange:true});
}

// ============ 选股页面 ============
async function loadScreen(){
  var ct=document.getElementById("pageContent");
  ct.innerHTML=
    '<div class="panel" style="margin-bottom:1.5rem"><div class="panel-header"><span class="title">筛选条件</span><span class="info">多因子选股</span></div><div class="panel-body">'+
      '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:1rem">'+
        '<div><label style="font-size:.7rem;color:var(--text-dim)">最小成交量(手)</label><input type="number" id="fMinVol" placeholder="如 100000" style="width:100%;padding:.4rem;background:#0a0a15;border:1px solid var(--border);color:var(--text);border-radius:4px;font-size:.8rem"></div>'+
        '<div><label style="font-size:.7rem;color:var(--text-dim)">最大成交量(手)</label><input type="number" id="fMaxVol" placeholder="留空不限" style="width:100%;padding:.4rem;background:#0a0a15;border:1px solid var(--border);color:var(--text);border-radius:4px;font-size:.8rem"></div>'+
        '<div><label style="font-size:.7rem;color:var(--text-dim)">最小 PE</label><input type="number" id="fMinPE" placeholder="如 0" step="0.1" style="width:100%;padding:.4rem;background:#0a0a15;border:1px solid var(--border);color:var(--text);border-radius:4px;font-size:.8rem"></div>'+
        '<div><label style="font-size:.7rem;color:var(--text-dim)">最大 PE</label><input type="number" id="fMaxPE" placeholder="如 30" step="0.1" style="width:100%;padding:.4rem;background:#0a0a15;border:1px solid var(--border);color:var(--text);border-radius:4px;font-size:.8rem"></div>'+
        '<div><label style="font-size:.7rem;color:var(--text-dim)">最小 PB</label><input type="number" id="fMinPB" placeholder="如 0" step="0.1" style="width:100%;padding:.4rem;background:#0a0a15;border:1px solid var(--border);color:var(--text);border-radius:4px;font-size:.8rem"></div>'+
        '<div><label style="font-size:.7rem;color:var(--text-dim)">最大 PB</label><input type="number" id="fMaxPB" placeholder="如 3" step="0.1" style="width:100%;padding:.4rem;background:#0a0a15;border:1px solid var(--border);color:var(--text);border-radius:4px;font-size:.8rem"></div>'+
      '</div>'+
      '<div style="margin-top:1rem;display:flex;gap:1rem;align-items:center;flex-wrap:wrap">'+
        '<label style="font-size:.7rem;color:var(--text-dim)">排序:</label>'+
        '<select id="fSort" style="padding:.4rem;background:#0a0a15;border:1px solid var(--border);color:var(--text);border-radius:4px;font-size:.8rem">'+
          '<option value="volume">成交量</option><option value="change_pct">涨跌幅</option><option value="pe">市盈率</option><option value="pb">市净率</option><option value="turnover_rate">换手率</option></select>'+
        '<label style="font-size:.7rem;color:var(--text-dim);margin-left:1rem">显示条数:</label>'+
        '<select id="fLimit" style="padding:.4rem;background:#0a0a15;border:1px solid var(--border);color:var(--text);border-radius:4px;font-size:.8rem">'+
          '<option value="20">20</option><option value="50" selected>50</option><option value="100">100</option></select>'+
        '<button class="btn btn-glow btn-sm" onclick="doScreen()">执行筛选</button>'+
        '<span style="font-size:.7rem;color:var(--text-dim)">快捷:</span>'+
        '<button class="btn btn-outline btn-sm" onclick="quickScreen(\"value\")">低估值</button>'+
        '<button class="btn btn-outline btn-sm" onclick="quickScreen(\"volume\")">放量</button>'+
        '<button class="btn btn-outline btn-sm" onclick="quickScreen(\"growth\")">成长</button>'+
      '</div></div></div>'+
    '<div class="panel"><div class="panel-header"><span class="title">筛选结果</span><span class="info" id="screenInfo">点击上方按钮开始筛选</span></div>'+
      '<div class="panel-body" style="padding:0;max-height:500px;overflow:auto" id="screenResults">'+
        '<div style="text-align:center;padding:3rem;color:var(--text-dim)">设置条件后点击筛选</div></div></div>';
}

function quickScreen(type){
  var presets={
    value:{min_pe:0,max_pe:20,max_pb:2,min_volume:500000,sort:"pe",label:"低估值 (PE<20 PB<2 成交量>50万)"},
    volume:{min_volume:2000000,sort:"volume",label:"放量 (成交量>200万)"},
    growth:{min_pe:0,max_pe:50,min_volume:1000000,sort:"change_pct",label:"成长 (PE<50 成交量>100万)"}
  };
  var p=presets[type];if(!p)return;
  if(p.min_pe!=null)document.getElementById("fMinPE").value=p.min_pe;
  if(p.max_pe!=null)document.getElementById("fMaxPE").value=p.max_pe;
  if(p.max_pb!=null)document.getElementById("fMaxPB").value=p.max_pb;
  if(p.min_volume!=null)document.getElementById("fMinVol").value=p.min_volume;
  if(p.sort)document.getElementById("fSort").value=p.sort;
  document.getElementById("screenInfo").textContent="快捷: "+p.label;
  doScreen();
}

async function doScreen(){
  function getVal(id){var el=document.getElementById(id);return el&&el.value?Number(el.value):null}
  var body={
    min_volume:getVal("fMinVol"),max_volume:getVal("fMaxVol"),
    min_pe:getVal("fMinPE"),max_pe:getVal("fMaxPE"),
    min_pb:getVal("fMinPB"),max_pb:getVal("fMaxPB"),
    sort:document.getElementById("fSort")?document.getElementById("fSort").value:"volume",
    limit:Number(document.getElementById("fLimit")?document.getElementById("fLimit").value:50)
  };
  document.getElementById("screenResults").innerHTML='<div class="loading">筛选中...</div>';
  var r=await api("/api/screen",{method:"POST",body:JSON.stringify(body)});
  var sr=document.getElementById("screenResults");
  if(!r.success){sr.innerHTML='<div style="text-align:center;padding:2rem;color:var(--neon-pink)">筛选失败: '+r.error+'</div>';return}
  document.getElementById("screenInfo").innerHTML='匹配 <span class="count-badge">'+r.data.total_matches+'</span> 只';
  if(!r.data.results.length){sr.innerHTML='<div style="text-align:center;padding:2rem;color:var(--text-dim)">未找到匹配标的</div>';return}
  sr.innerHTML='<table class="data-table"><thead><tr><th>代码</th><th>名称</th><th>最新价</th><th>涨跌幅</th><th>成交量(万手)</th><th>PE</th><th>PB</th><th>换手率</th><th>市值(亿)</th></tr></thead>'+
    '<tbody>'+r.data.results.map(function(s){return '<tr><td class="code">'+s.code+'</td><td class="name">'+s.name+'</td><td>'+fmtMoney(s.price)+'</td><td class="'+chgClass(s.change_pct)+'">'+chgSign(s.change_pct)+'%</td><td>'+(s.volume?fmt(s.volume/10000,1):"-")+'</td><td>'+(s.pe?fmt(s.pe,1):"-")+'</td><td>'+(s.pb?fmt(s.pb,1):"-")+'</td><td>'+(s.turnover_rate?fmt(s.turnover_rate,2)+"%":"-")+'</td><td>'+(s.market_cap?fmt(s.market_cap/1e8,0):"-")+'</td></tr>'}).join("")+'</tbody></table>';
}

// ============ 回测页面 ============
async function loadBacktest(){
  var ct=document.getElementById("pageContent");
  ct.innerHTML=
    '<div class="panel" style="margin-bottom:1.5rem"><div class="panel-header"><span class="title">回测参数</span></div><div class="panel-body">'+
      '<div style="display:flex;gap:1rem;align-items:center;flex-wrap:wrap">'+
        '<label style="font-size:.7rem;color:var(--text-dim)">策略:</label>'+
        '<select id="btStrategy" style="padding:.4rem;background:#0a0a15;border:1px solid var(--border);color:var(--text);border-radius:4px;font-size:.8rem">'+
          '<option value="momentum">动量策略</option><option value="mean_reversion">均值回归</option><option value="value">价值因子</option><option value="ml_alpha">ML Alpha</option></select>'+
        '<label style="font-size:.7rem;color:var(--text-dim);margin-left:1rem">回测天数:</label>'+
        '<select id="btDays" style="padding:.4rem;background:#0a0a15;border:1px solid var(--border);color:var(--text);border-radius:4px;font-size:.8rem">'+
          '<option value="252">1年</option><option value="504">2年</option><option value="756">3年</option><option value="1260" selected>5年</option></select>'+
        '<button class="btn btn-glow btn-sm" onclick="doBacktest()">&#9654; 开始回测</button>'+
      '</div></div></div><div id="btResults"></div>';
  setTimeout(doBacktest,300);
}

async function doBacktest(){
  document.getElementById("btResults").innerHTML='<div class="loading">回测计算中...</div>';
  var body={strategy:document.getElementById("btStrategy").value,days:Number(document.getElementById("btDays").value)};
  var r=await api("/api/backtest",{method:"POST",body:JSON.stringify(body)});
  var bx=document.getElementById("btResults");
  if(!r.success){bx.innerHTML='<div class="panel" style="padding:2rem;text-align:center;color:var(--neon-pink)">'+r.error+'</div>';return}
  var d=r.data;
  bx.innerHTML=
    '<div class="stat-row" style="grid-template-columns:repeat(5,1fr)">'+
      '<div class="stat-card"><div class="stat-label">累计收益</div><div class="stat-value '+chgClass(d.total_return)+'">'+chgSign(d.total_return)+'%</div></div>'+
      '<div class="stat-card"><div class="stat-label">年化收益</div><div class="stat-value green">+'+d.annual_return+'%</div></div>'+
      '<div class="stat-card"><div class="stat-label">夏普比率</div><div class="stat-value cyan">'+d.sharpe_ratio+'</div></div>'+
      '<div class="stat-card"><div class="stat-label">最大回撤</div><div class="stat-value pink">'+d.max_drawdown+'%</div></div>'+
      '<div class="stat-card"><div class="stat-label">胜率</div><div class="stat-value amber">'+d.win_rate+'%</div></div>'+
    '</div>'+
    '<div class="panel"><div class="panel-header"><span class="title">净值曲线</span><span class="info">策略 vs 基准</span></div>'+
      '<div class="panel-body chart-box" id="btChart"></div></div>';
  drawDualChart("btChart",d.chart_data);
}

// ============ 组合管理 ============
var holdings=[{code:"600519",name:"贵州茅台",weight:0.2},{code:"300750",name:"宁德时代",weight:0.2},{code:"000858",name:"五粮液",weight:0.15},{code:"601318",name:"中国平安",weight:0.15},{code:"002594",name:"比亚迪",weight:0.15},{code:"688981",name:"中芯国际",weight:0.15}];

function renderHoldings(){
  document.getElementById("pfHoldings").innerHTML=holdings.map(function(h,i){
    return '<div style="display:flex;align-items:center;gap:8px;margin-bottom:4px;font-size:.8rem">'+
      '<span style="width:80px;color:var(--neon-cyan);font-family:var(--font-mono)">'+h.code+'</span><span style="width:100px">'+h.name+'</span>'+
      '<input type="range" min="1" max="50" value="'+Math.round(h.weight*100)+'" oninput="holdings['+i+'].weight=this.value/100;renderHoldings()" style="flex:1">'+
      '<span style="width:50px;text-align:right">'+Math.round(h.weight*100)+'%</span>'+
      '<button class="btn btn-outline btn-sm" style="padding:.15rem .5rem;font-size:.6rem" onclick="holdings.splice('+i+',1);renderHoldings()">&times;</button></div>';
  }).join("");
}

function openAddHolding(){
  showModal("添加持仓",'<div style="display:flex;gap:.5rem"><input id="addCode" placeholder="股票代码 如 600519" style="flex:1"><input id="addName" placeholder="股票名称" style="flex:1"></div>',function(){
    var c=document.getElementById("addCode").value.trim(),n=document.getElementById("addName").value.trim();
    if(!c||c.length!==6){showToast("请输入6位股票代码",true);return false}
    holdings.push({code:c,name:n||c,weight:.1});renderHoldings();return true
  });
}

async function loadPortfolio(){
  var ct=document.getElementById("pageContent");
  ct.innerHTML=
    '<div class="panel" style="margin-bottom:1.5rem"><div class="panel-header"><span class="title">组合优化</span></div><div class="panel-body">'+
      '<div id="pfHoldings"></div>'+
      '<div style="margin-top:1rem"><button class="btn btn-outline btn-sm" onclick="openAddHolding()">+ 添加持仓</button> <button class="btn btn-glow btn-sm" onclick="doPortfolioOpt()">&#9654; 优化计算</button></div>'+
    '</div></div><div id="pfResults"></div>';
  renderHoldings();
  setTimeout(doPortfolioOpt,300);
}

async function doPortfolioOpt(){
  document.getElementById("pfResults").innerHTML='<div class="loading">优化计算中...</div>';
  var r=await api("/api/portfolio/optimize",{method:"POST",body:JSON.stringify({stocks:holdings})});
  var bx=document.getElementById("pfResults");
  if(!r.success){bx.innerHTML='<div class="panel" style="padding:2rem;color:var(--neon-pink)">'+r.error+'</div>';return}
  var d=r.data;
  bx.innerHTML=
    '<div class="stat-row" style="grid-template-columns:repeat(4,1fr)">'+
      '<div class="stat-card"><div class="stat-label">预期年化收益</div><div class="stat-value green">+'+d.portfolio_return+'%</div></div>'+
      '<div class="stat-card"><div class="stat-label">组合波动率</div><div class="stat-value amber">'+d.portfolio_volatility+'%</div></div>'+
      '<div class="stat-card"><div class="stat-label">夏普比率</div><div class="stat-value cyan">'+d.sharpe_ratio+'</div></div>'+
      '<div class="stat-card"><div class="stat-label">最大回撤</div><div class="stat-value pink">'+d.max_drawdown+'%</div></div>'+
    '</div>'+
    '<div class="grid-2">'+
      '<div class="panel"><div class="panel-header"><span class="title">组合净值</span></div><div class="panel-body chart-box" id="pfChart"></div></div>'+
      '<div class="panel"><div class="panel-header"><span class="title">风险贡献</span></div><div class="panel-body">'+
        (d.holdings||[]).map(function(h){return '<div class="bar-row"><span class="label">'+h.name+'</span><div class="bar-track"><div class="bar-fill" style="width:'+Math.abs(h.contribution)+'%;background:linear-gradient(90deg,var(--neon-cyan),var(--neon-purple))"></div></div><span class="bar-val">'+fmt(h.contribution,1)+'%</span></div>'}).join("")+
      '</div></div></div>';
  drawSingleLineChart(document.getElementById("pfChart"),{chart_data:d.chart_data},{color:"#b347ea"});
}

// ============ 风控页面 ============
async function loadRisk(){
  var ct=document.getElementById("pageContent");
  ct.innerHTML=
    '<div class="panel" style="margin-bottom:1.5rem"><div class="panel-header"><span class="title">风险参数</span></div><div class="panel-body">'+
      '<div style="display:flex;gap:1rem;align-items:center">'+
        '<label style="font-size:.7rem;color:var(--text-dim)">评估周期:</label>'+
        '<select id="riskDays" style="padding:.4rem;background:#0a0a15;border:1px solid var(--border);color:var(--text);border-radius:4px;font-size:.8rem">'+
          '<option value="252">1年</option><option value="504">2年</option><option value="1260" selected>5年</option></select>'+
        '<button class="btn btn-glow btn-sm" onclick="doRiskCalc()">计算风险指标</button>'+
      '</div></div></div><div id="riskResults"></div>';
  setTimeout(doRiskCalc,300);
}

async function doRiskCalc(){
  document.getElementById("riskResults").innerHTML='<div class="loading">计算中...</div>';
  var r=await api("/api/risk/metrics",{method:"POST",body:JSON.stringify({days:Number(document.getElementById("riskDays").value)})});
  var bx=document.getElementById("riskResults");
  if(!r.success){bx.innerHTML='<div class="panel" style="padding:2rem;color:var(--neon-pink)">'+r.error+'</div>';return}
  var d=r.data;
  bx.innerHTML=
    '<div class="stat-row" style="grid-template-columns:repeat(4,1fr)">'+
      '<div class="stat-card"><div class="stat-label">VaR (95%)</div><div class="stat-value pink">'+d.var_95+'%</div><div class="stat-change">日度</div></div>'+
      '<div class="stat-card"><div class="stat-label">VaR (99%)</div><div class="stat-value pink">'+d.var_99+'%</div><div class="stat-change">日度</div></div>'+
      '<div class="stat-card"><div class="stat-label">CVaR (95%)</div><div class="stat-value pink">'+d.cvar_95+'%</div><div class="stat-change">条件风险价值</div></div>'+
      '<div class="stat-card"><div class="stat-label">最大回撤</div><div class="stat-value pink">'+d.max_drawdown+'%</div></div>'+
    '</div>'+
    '<div class="stat-row" style="grid-template-columns:repeat(3,1fr)">'+
      '<div class="stat-card"><div class="stat-label">年化波动率</div><div class="stat-value amber">'+d.annual_volatility+'%</div></div>'+
      '<div class="stat-card"><div class="stat-label">偏度</div><div class="stat-value '+chgClass(d.skewness)+'">'+fmt(d.skewness,2)+'</div></div>'+
      '<div class="stat-card"><div class="stat-label">峰度</div><div class="stat-value cyan">'+fmt(d.kurtosis,2)+'</div></div>'+
    '</div>'+
    '<div class="panel"><div class="panel-header"><span class="title">滚动波动率 (20日)</span></div><div class="panel-body chart-box" id="riskChart"></div></div>';
  drawSingleLineChart(document.getElementById("riskChart"),{chart_data:d.chart_data},{color:"#ff2d70"});
}

// ============ 通用图表绘制 ============
function drawSingleLineChart(bx,data,opts){
  if(!bx||!data.chart_data||!data.chart_data.length)return;
  opts=opts||{};var color=opts.color||"#00e5ff";
  var cd=data.chart_data,vals=cd.map(function(d){return d.value});
  var min=Math.min.apply(null,vals),max=Math.max.apply(null,vals),range=max-min||1;
  var w=600,h=280,pl=50,pr=20,pt=20,pb=30,cw=w-pl-pr,ch=h-pt-pb;
  function xs(i){return pl+(i/(cd.length-1))*cw}
  function ys(v){return pt+ch-((v-min)/range)*ch}
  var pts=cd.map(function(d,i){return xs(i)+","+ys(d.value)}).join(" ");
  var area=xs(0)+","+(h-pb)+" "+cd.map(function(d,i){return xs(i)+","+ys(d.value)}).join(" ")+" "+xs(cd.length-1)+","+(h-pb);
  var html='<svg viewBox="0 0 '+w+" "+h+'" style="width:100%;height:260px">'+
    '<defs><linearGradient id="lcGrad" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="'+color+'" stop-opacity=".15"/><stop offset="100%" stop-color="'+color+'" stop-opacity="0"/></linearGradient></defs>'+
    '<line x1="'+pl+'" y1="'+pt+'" x2="'+pl+'" y2="'+(h-pb)+'" stroke="rgba(255,255,255,.04)"/>'+
    '<line x1="'+pl+'" y1="'+(h-pb)+'" x2="'+(w-pr)+'" y2="'+(h-pb)+'" stroke="rgba(255,255,255,.04)"/>'+
    '<polygon points="'+area+'" fill="url(#lcGrad)"/>'+
    '<polyline points="'+pts+'" fill="none" stroke="'+color+'" stroke-width="2" stroke-linejoin="round"/></svg>';
  if(opts.showChange){var last=cd[cd.length-1];html='<div style="margin-bottom:.5rem;font-family:var(--font-mono);font-size:.7rem;color:var(--neon-cyan)">'+(opts.label||"")+'</div>'+html}
  bx.innerHTML=html;
}

function drawDualChart(boxId,data){
  var bx=document.getElementById(boxId);if(!bx||!data.length)return;
  var sv=data.map(function(d){return d.strategy}),bv=data.map(function(d){return d.benchmark});
  var all=sv.concat(bv);var min=Math.min.apply(null,all),max=Math.max.apply(null,all),range=max-min||1;
  var w=600,h=320,pl=50,pr=20,pt=20,pb=40,cw=w-pl-pr,ch=h-pt-pb;
  function xs(i){return pl+(i/(data.length-1))*cw}
  function ys(v){return pt+ch-((v-min)/range)*ch}
  var sPts=data.map(function(d,i){return xs(i)+","+ys(d.strategy)}).join(" ");
  var bPts=data.map(function(d,i){return xs(i)+","+ys(d.benchmark)}).join(" ");
  var area=xs(0)+","+(h-pb)+" "+data.map(function(d,i){return xs(i)+","+ys(d.strategy)}).join(" ")+" "+xs(data.length-1)+","+(h-pb);
  bx.innerHTML=
    '<div class="chart-legend"><span><span class="dot" style="background:var(--neon-cyan)"></span>策略</span><span><span class="dot" style="background:var(--neon-amber)"></span>基准</span></div>'+
    '<svg viewBox="0 0 '+w+" "+h+'" style="width:100%;height:280px">'+
      '<defs><linearGradient id="btGrad" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="#00e5ff" stop-opacity=".15"/><stop offset="100%" stop-color="#00e5ff" stop-opacity="0"/></linearGradient></defs>'+
      '<line x1="'+pl+'" y1="'+pt+'" x2="'+pl+'" y2="'+(h-pb)+'" stroke="rgba(255,255,255,.04)"/>'+
      '<line x1="'+pl+'" y1="'+(h-pb)+'" x2="'+(w-pr)+'" y2="'+(h-pb)+'" stroke="rgba(255,255,255,.04)"/>'+
      '<polygon points="'+area+'" fill="url(#btGrad)"/>'+
      '<polyline points="'+bPts+'" fill="none" stroke="#ffb000" stroke-width="1.5" stroke-dasharray="6,3" stroke-linejoin="round"/>'+
      '<polyline points="'+sPts+'" fill="none" stroke="#00e5ff" stroke-width="2" stroke-linejoin="round"/></svg>';
}

// ============ 自选管理 ============
function openAddWatchlist(){
  showModal("添加自选股",'<input id="wlCode" placeholder="股票代码 如 600519"><input id="wlName" placeholder="股票名称">',async function(){
    var c=document.getElementById("wlCode").value.trim(),n=document.getElementById("wlName").value.trim();
    if(!c){showToast("请输入股票代码",true);return false}
    var r=await api("/api/watchlist",{method:"POST",body:JSON.stringify({code:c,name:n})});
    if(r.success)showToast(r.message);else showToast(r.error,true);
    return true
  });
}

// ============ 刷新 ============
function refreshAll(){
  var p=window.location.pathname;
  if(p==="/"||p==="")loadDashboard();
  else if(p==="/screen")doScreen();
  else if(p==="/backtest")doBacktest();
  else if(p==="/portfolio")doPortfolioOpt();
  else if(p==="/risk")doRiskCalc();
}

// ============ 路由初始化 ============
(function route(){
  var p=window.location.pathname;
  if(p==="/"||p==="")loadDashboard();
  else if(p==="/screen")loadScreen();
  else if(p==="/backtest")loadBacktest();
  else if(p==="/portfolio")loadPortfolio();
  else if(p==="/risk")loadRisk();
})();

// SPA 导航
document.querySelectorAll(".sidebar-nav a").forEach(function(a){
  a.addEventListener("click",function(e){
    e.preventDefault();var url=a.getAttribute("href");
    document.querySelectorAll(".sidebar-nav a").forEach(function(x){x.classList.remove("active")});
    a.classList.add("active");history.pushState(null,"",url);
    if(url==="/"||url==="")loadDashboard();
    else if(url==="/screen")loadScreen();
    else if(url==="/backtest")loadBacktest();
    else if(url==="/portfolio")loadPortfolio();
    else if(url==="/risk")loadRisk();
  });
});
