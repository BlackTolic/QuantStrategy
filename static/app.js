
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
function fmt(n,dec){dec=(dec===undefined||dec===null)?2:dec;return Number(n).toFixed(dec)}
function fmtMoney(n){return Number(n).toLocaleString("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:2})}
function fmtCap(yi){if(yi==null)return "-";if(yi>=10000)return fmt(yi/10000,2)+" 万亿";return fmt(yi,0)+" 亿"}
function chgClass(v){return v>0?"up":v<0?"down":""}
function chgSign(v){return v>0?"+"+fmt(v):fmt(v)}
function showToast(msg,isErr){var t=document.createElement("div");t.className="toast"+(isErr?" error":"");t.textContent=msg;document.body.appendChild(t);setTimeout(function(){t.remove()},3000)}
function showModal(title,bodyHtml,onSave){
  var ov=document.getElementById("modalOverlay"),mb=document.getElementById("modalBox");
  mb.className="modal";
  mb.innerHTML='<h3>'+title+'</h3>'+bodyHtml+'<div class="btn-row"><button class="btn btn-outline btn-sm" onclick="closeModal()">取消</button><button class="btn btn-glow btn-sm" id="modalSaveBtn">确认</button></div>';
  ov.classList.add("show");
  document.getElementById("modalSaveBtn").onclick=function(){var rs=onSave();if(rs!==false)closeModal()}
}
function closeModal(){
  var ov=document.getElementById("modalOverlay");
  ov.classList.remove("show");
  ov.classList.remove("modal-overlay-wide");
  var mb=document.getElementById("modalBox");if(mb)mb.className="modal";
}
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
    '</div>'+
    '<div class="panel" style="margin-bottom:1.5rem"><div class="panel-header"><span class="title">情绪温度</span><span class="info" id="sentimentDate">技术面合成 · 0-100</span></div>'+
      '<div class="panel-body"><div class="sentiment-gauge" id="sentimentGauge"><div class="loading">加载中...</div></div>'+
        '<div style="margin-top:1.2rem" id="sentimentComp"></div>'+
        '<div style="margin-top:1.2rem;border-top:1px solid var(--border);padding-top:.9rem">'+
          '<div style="font-size:.68rem;color:var(--text-dim);margin-bottom:.4rem;letter-spacing:1px">温度走势 · 近 120 交易日</div>'+
          '<div id="sentimentTrend" style="height:120px"></div></div></div></div>'+
    '<div class="grid-2">'+
      '<div class="panel"><div class="panel-header"><span class="title">融资余额走势</span><span class="info" id="marginInfo">全市场 · 亿元</span></div>'+
        '<div class="panel-body"><div class="margin-legend"><span><span class="dot" style="background:var(--neon-amber)"></span>融资余额(亿)</span><span><span class="dot" style="background:var(--neon-purple)"></span>融资买入额(亿)</span></div>'+
        '<div class="chart-box" id="marginChart" style="height:280px"><div class="loading">加载中...</div></div></div></div>'+
      '<div class="panel"><div class="panel-header"><span class="title">市场宽度</span><span class="info" id="widthInfo">涨跌家数与量能</span></div>'+
        '<div class="panel-body"><div class="width-grid" id="widthGrid"></div>'+
        '<div style="margin-top:1rem" id="momentumBox"></div></div></div>'+
    '</div>';
  animateNum("cntStocks",d.total_stocks);
  loadIndexChart();
  loadSentiment();
  loadMargin();
}

// ============ 情绪温度面板 ============
var SENTIMENT_COLORS={"冰点":"#00e5ff","偏冷":"#39ff14","中性":"#ffb000","偏热":"#ff8c00","过热":"#ff2d70","未知":"#666"};

function sentimentColor(level){return SENTIMENT_COLORS[level]||"#ffb000"}

async function loadSentiment(){
  var box=document.getElementById("sentimentGauge");
  var compBox=document.getElementById("sentimentComp");
  if(!box)return;
  var r=await api("/api/market/sentiment?days=120");
  if(!r.success||!r.data||r.data.current==null){
    box.innerHTML='<div style="color:var(--text-dim);font-size:.75rem">情绪数据尚未同步,请运行 <code>python -m data_pipeline.sync_runner breadth</code></div>';
    compBox.innerHTML="";return;
  }
  var d=r.data,c=d.components||{},score=Number(d.current),level=d.level;
  var color=sentimentColor(level);
  // 环形进度:半径 60,周长 2*PI*60
  var C=2*Math.PI*60,offset=C*(1-score/100);
  var prevScore=d.change!=null?score-d.change:score;
  var prevOffset=C*(1-prevScore/100);
  box.innerHTML=
    '<div class="gauge-ring">'+
      '<svg viewBox="0 0 150 150">'+
        '<circle class="gauge-track" cx="75" cy="75" r="60"/>'+
        '<circle class="gauge-arc" cx="75" cy="75" r="60" stroke="'+color+'" '+
          'stroke-dasharray="'+C.toFixed(1)+'" stroke-dashoffset="'+offset.toFixed(1)+'"/>'+
      '</svg>'+
      '<div class="gauge-center"><div class="score">'+fmt(score,1)+'</div>'+
        '<div class="level" style="color:'+color+'">'+level+'</div></div>'+
    '</div>'+
    '<div class="gauge-meta">'+
      '<div class="row"><span class="k">交易日</span><span class="v">'+(d.latest&&d.latest.date||"-")+'</span></div>'+
      '<div class="row"><span class="k">较昨日</span><span class="v '+chgClass(d.change)+'">'+(d.change==null?"-":chgSign(d.change))+'</span></div>'+
      '<div class="row"><span class="k">上涨家数</span><span class="v up">'+(d.latest&&d.latest.up_count!=null?d.latest.up_count:"-")+'</span></div>'+
      '<div class="row"><span class="k">下跌家数</span><span class="v down">'+(d.latest&&d.latest.down_count!=null?d.latest.down_count:"-")+'</span></div>'+
      '<div class="row"><span class="k">涨停 / 跌停</span><span class="v"><span class="up">'+(c.limit_up_count!=null?c.limit_up_count:"-")+'</span> / <span class="down">'+(c.limit_down_count!=null?c.limit_down_count:"-")+'</span></span></div>'+
    '</div>';
  var dt=document.getElementById("sentimentDate");
  if(dt)dt.textContent="技术面合成 · 0-100 · "+(d.latest&&d.latest.date||"");

  // 分项进度条
  var limitNet=(c.limit_up_count!=null&&c.limit_down_count!=null)?(c.limit_up_count-c.limit_down_count):null;
  var rows=[
    {k:"上涨占比",v:c.advance_ratio,max:100,unit:"%",color:"var(--neon-green)",digits:1},
    {k:"涨跌停净",v:limitNet,max:200,unit:" 家",color:"var(--neon-cyan)",signed:true,digits:0},
    {k:"量能分位",v:c.amount_percentile,max:100,unit:"%",color:"var(--neon-purple)",digits:1},
    {k:"5日动量",v:c.index_chg_5d,max:6,unit:"%",color:"var(--neon-amber)",signed:true,digits:2}
  ];
  compBox.innerHTML=
    '<div style="font-size:.68rem;color:var(--text-dim);margin-bottom:.6rem;letter-spacing:1px">温度构成 (上涨占比 35% · 涨跌停 20% · 量能 20% · 动量 25%)</div>'+
    rows.map(function(row){
      var pct=row.max?Math.min(100,Math.abs(row.v||0)/row.max*100):0;
      var fill=row.signed&&row.v<0?"linear-gradient(90deg,var(--neon-pink),var(--neon-pink))":row.color;
      var num;
      if(row.v==null){num="-"}
      else if(row.signed){num=(row.v>0?"+":"")+fmt(row.v,row.digits==null?1:row.digits)+row.unit}
      else{num=fmt(row.v,row.digits==null?1:row.digits)+row.unit}
      return '<div class="comp-row"><span class="c-label">'+row.k+'</span>'+
        '<div class="c-track"><div class="c-fill" style="width:'+pct.toFixed(1)+'%;background:'+fill+'"></div></div>'+
        '<span class="c-val">'+num+'</span></div>';
    }).join("");

  drawSentimentTrend(d.chart_data||[]);

  // 市场宽度面板与情绪温度共用同一个接口(避免重复请求)
  renderBreadth(d);
}

// ============ 市场宽度面板 ============
// 由 loadSentiment 调入,数据源为 /api/market/sentiment
function renderBreadth(d){
  var grid=document.getElementById("widthGrid");
  var mom=document.getElementById("momentumBox");
  if(!grid||!d||!d.latest)return;
  var l=d.latest,c=d.components||{};
  var items=[
    {label:"上涨家数",value:l.up_count,sub:"占比 "+(c.advance_ratio!=null?fmt(c.advance_ratio,1)+"%":"-"),cls:"up"},
    {label:"下跌家数",value:l.down_count,sub:"占比 "+(l.total_stocks&&l.up_count!=null?fmt((l.down_count/l.total_stocks*100),1)+"%":"-"),cls:"down"},
    {label:"涨停",value:l.limit_up_count,sub:"封板家数",cls:"up"},
    {label:"跌停",value:l.limit_down_count,sub:"封板家数",cls:"down"},
    {label:"成交额",value:c.turnover_amount!=null?fmt(c.turnover_amount/10000,1):"-",sub:"万亿",cls:"cyan"},
    {label:"量能分位",value:c.amount_percentile!=null?fmt(c.amount_percentile,0):"-",sub:"近120日",cls:"amber"}
  ];
  // 杠杆水平:融资余额 / 总市值(本地无流通市值,用总市值口径)
  if(d.leverage){
    items.push({label:"杠杆水平",value:fmt(d.leverage.margin_to_mv,2),sub:"融资余额/总市值 "+d.leverage.date,cls:"purple"});
  }
  grid.innerHTML=items.map(function(it){
    var color=it.cls==="up"?"var(--neon-green)":it.cls==="down"?"var(--neon-pink)":it.cls==="cyan"?"var(--neon-cyan)":it.cls==="purple"?"var(--neon-purple)":"var(--neon-amber)";
    return '<div class="width-item"><div class="w-label">'+it.label+'</div>'+
      '<div class="w-value" style="color:'+color+'">'+it.value+'</div>'+
      '<div class="w-sub">'+it.sub+'</div></div>';
  }).join("");

  // 指数动量
  if(!mom)return;
  var rows=[
    {k:"沪深300 5日",v:c.index_chg_5d},
    {k:"沪深300 20日",v:c.index_chg_20d},
    {k:"20日回撤",v:c.index_drawdown}
  ];
  mom.innerHTML=
    '<div style="font-size:.68rem;color:var(--text-dim);margin-bottom:.5rem;letter-spacing:1px">指数动量 · 沪深300</div>'+
    rows.map(function(r){
      var cls=r.v==null?"":r.v>0?"up":r.v<0?"down":"";
      return '<div class="bar-row"><span class="label">'+r.k+'</span>'+
        '<div class="bar-track"><div class="bar-fill" style="width:'+Math.min(100,Math.abs(r.v||0)*10)+'%;background:'+(r.v>0?"var(--neon-green)":r.v<0?"var(--neon-pink)":"var(--neon-cyan)")+'"></div></div>'+
        '<span class="bar-val '+cls+'">'+(r.v==null?"-":chgSign(r.v)+"%")+'</span></div>';
    }).join("");
}

// ============ 情绪温度走势 ============
function drawSentimentTrend(cd){
  var box=document.getElementById("sentimentTrend");
  if(!box)return;
  var pts=cd.filter(function(x){return x.value!=null});
  if(pts.length<2){box.innerHTML='<div style="color:var(--text-dim);font-size:.7rem">数据不足</div>';return}
  var w=600,h=120,pl=34,pr=12,pt=10,pb=20,cw=w-pl-pr,ch=h-pt-pb;
  function xs(i){return pl+(i/((pts.length-1)||1))*cw}
  function ys(v){return pt+ch-(v/100)*ch}
  var line=pts.map(function(x,i){return xs(i)+","+ys(x.value)}).join(" ");
  var area=xs(0)+","+(h-pb)+" "+pts.map(function(x,i){return xs(i)+","+ys(x.value)}).join(" ")+" "+xs(pts.length-1)+","+(h-pb);
  // 0/50/100 参考线
  var grid="";
  [0,50,100].forEach(function(v){
    grid+='<line x1="'+pl+'" y1="'+ys(v)+'" x2="'+(w-pr)+'" y2="'+ys(v)+'" stroke="rgba(255,255,255,.05)"/>';
    grid+='<text x="'+(pl-5)+'" y="'+(ys(v)+3)+'" fill="#666" font-size="8" text-anchor="end">'+v+'</text>';
  });
  var xTicks="";
  var step=Math.max(1,Math.floor(pts.length/5));
  pts.forEach(function(x,i){
    if(i%step!==0&&i!==pts.length-1)return;
    xTicks+='<text x="'+xs(i)+'" y="'+(h-pb+13)+'" fill="#666" font-size="8" text-anchor="middle">'+String(x.date).slice(2,10)+'</text>';
  });
  box.innerHTML=
    '<svg viewBox="0 0 '+w+" "+h+'" style="width:100%;height:110px">'+
      '<defs><linearGradient id="stGrad" x1="0" y1="0" x2="0" y2="1">'+
        '<stop offset="0%" stop-color="#00e5ff" stop-opacity=".25"/><stop offset="100%" stop-color="#00e5ff" stop-opacity="0"/></linearGradient></defs>'+
      grid+'<polygon points="'+area+'" fill="url(#stGrad)"/>'+
      '<polyline points="'+line+'" fill="none" stroke="#00e5ff" stroke-width="1.6" stroke-linejoin="round"/>'+
      xTicks+
      '<circle cx="'+xs(pts.length-1)+'" cy="'+ys(pts[pts.length-1].value)+'" r="3" fill="#00e5ff"/>'+
    '</svg>';
}

// ============ 融资余额面板 ============
async function loadMargin(){
  var bx=document.getElementById("marginChart");
  if(!bx)return;
  var r=await api("/api/market/margin?days=250");
  if(!r.success||!r.data||!(r.data.chart_data||[]).length){
    bx.innerHTML='<div style="color:var(--text-dim);font-size:.75rem">两融数据尚未同步,请运行 <code>python -m data_pipeline.sync_runner margin</code></div>';
    return;
  }
  var d=r.data,cd=d.chart_data;
  var info=document.getElementById("marginInfo");
  if(info){
    // 口径:本地 circ_mv(流通市值)全为 NULL,只能除以总市值,故明确标注
    var lev=d.leverage?(" · 杠杆 "+fmt(d.leverage.margin_to_mv,2)+"%(融资余额/总市值)"):"";
    info.textContent="全市场 · 亿元"+lev;
  }
  // 双序列:融资余额(主轴) + 融资买入额(次轴,按最大值缩放)
  var vals=cd.map(function(x){return x.value});
  var buys=cd.map(function(x){return x.buy_amount});
  var min=Math.min.apply(null,vals),max=Math.max.apply(null,vals),range=max-min||1;
  var maxBuy=Math.max.apply(null,buys)||1;
  var w=600,h=280,pl=56,pr=52,pt=20,pb=32,cw=w-pl-pr,ch=h-pt-pb;
  function xs(i){return pl+(i/((cd.length-1)||1))*cw}
  function ys(v){return pt+ch-((v-min)/range)*ch}
  function yb(v){return pt+ch-(v/maxBuy)*ch*0.55}
  var pts=cd.map(function(x,i){return xs(i)+","+ys(x.value)}).join(" ");
  var bPts=cd.map(function(x,i){return x.buy_amount!=null?xs(i)+","+yb(x.buy_amount):null}).filter(Boolean).join(" ");
  var area=xs(0)+","+(h-pb)+" "+cd.map(function(x,i){return xs(i)+","+ys(x.value)}).join(" ")+" "+xs(cd.length-1)+","+(h-pb);
  // 坐标轴刻度
  var yTicks="",bTicks="";
  for(var k=0;k<=4;k++){
    var tv=min+range*k/4,ty=ys(tv);
    yTicks+='<text x="'+(pl-6)+'" y="'+(ty+3)+'" fill="#666" font-size="9" text-anchor="end">'+Math.round(tv).toLocaleString()+'</text>';
    yTicks+='<line x1="'+pl+'" y1="'+ty+'" x2="'+(w-pr)+'" y2="'+ty+'" stroke="rgba(255,255,255,.04)"/>';
    var bv=maxBuy*k/4,by=yb(bv);
    bTicks+='<text x="'+(w-pr+6)+'" y="'+(by+3)+'" fill="#666" font-size="9">'+Math.round(bv).toLocaleString()+'</text>';
  }
  var xTicks="";
  var step=Math.max(1,Math.floor(cd.length/5));
  cd.forEach(function(x,i){
    if(i%step!==0&&i!==cd.length-1)return;
    xTicks+='<text x="'+xs(i)+'" y="'+(h-pb+14)+'" fill="#666" font-size="9" text-anchor="middle">'+String(x.date).slice(2,10)+'</text>';
  });
  bx.innerHTML=
    '<div style="display:flex;justify-content:space-between;align-items:baseline;margin-bottom:.3rem;font-family:var(--font-mono);font-size:.72rem">'+
      '<span style="color:#ffb000">'+fmt(d.current,0)+' <span style="font-size:.62rem;color:var(--text-dim)">亿元</span></span>'+
      '<span class="'+(d.change_pct>0?"up":d.change_pct<0?"down":"")+'">'+(d.change_pct==null?"":chgSign(d.change_pct)+"%")+' <span style="font-size:.62rem;color:var(--text-dim)">较前一日</span></span>'+
    '</div>'+
    '<svg viewBox="0 0 '+w+" "+h+'" style="width:100%;height:250px">'+
      '<defs><linearGradient id="mgGrad" x1="0" y1="0" x2="0" y2="1">'+
        '<stop offset="0%" stop-color="#ffb000" stop-opacity=".18"/><stop offset="100%" stop-color="#ffb000" stop-opacity="0"/></linearGradient></defs>'+
      '<polygon points="'+area+'" fill="url(#mgGrad)"/>'+
      yTicks+bTicks+xTicks+
      '<polyline points="'+bPts+'" fill="none" stroke="#b347ea" stroke-width="1.3" stroke-dasharray="5,3" stroke-linejoin="round" opacity=".85"/>'+
      '<polyline points="'+pts+'" fill="none" stroke="#ffb000" stroke-width="2" stroke-linejoin="round"/>'+
    '</svg>';
}

// ============ 大盘走势图 ============
async function loadIndexChart(){
  var bx=document.getElementById("indexChart");if(!bx)return;
  var r=await api("/api/market/index");
  if(!r.success||!r.data.chart_data){bx.innerHTML="<span style='color:var(--text-dim)'>暂无数据</span>";return}
  drawSingleLineChart(bx,r.data,{color:"#00e5ff",label:r.data.name,valuePrefix:"",showChange:true});
}

// ============ 选股页面 ============
var SCREEN_STATE={meta:null,groups:[],fields:[],columns:[],columnMap:{},coverage:{},
  sort:"total_mv",ascending:false,limit:50,activeColumns:[],collapsed:{},total:0,lastData:null,
  inputs:null,timer:null,presetLabel:"",pctWindow:"3y",percentileWindows:[]};

// 窗口化字段(估值百分位):界面用抽象 key,实际落到当前窗口的具体列
function screenFieldTarget(f){
  if(f.windowed&&f.targets)return f.targets[SCREEN_STATE.pctWindow]||f.key;
  return f.key;
}

var SCREEN_PRESETS={
  value:{label:"低估值蓝筹",filters:{"pe_ttm":{"min":0,"max":15},"pb":{"min":0,"max":2},"total_mv":{"min":200}}},
  growth:{label:"高成长",filters:{"yoy_revenue":{"min":20},"yoy_net_profit":{"min":20},"roe":{"min":10}}},
  trend:{label:"均线多头",filters:{"ma_bull":{"flag":true},"above_ma20":{"flag":true},"chg_20":{"min":0}}},
  rebound:{label:"超跌反弹",filters:{"dd_60":{"max":-30},"pos_60":{"max":30},"rsi_12":{"max":45}}},
  breakout:{label:"放量突破",filters:{"vol_ratio":{"min":2},"amount_ratio":{"min":1.5},"chg_5":{"min":3}}},
  quality:{label:"高毛利绩优",filters:{"gross_margin":{"min":30},"roe":{"min":15},"pe_ttm":{"min":0,"max":40}}}
};

// 默认折叠的分组(次要维度),避免条件区把结果挤到屏幕外
var SCREEN_DEFAULT_COLLAPSED=["momentum","oscillator","volume"];

async function loadScreen(){
  var ct=document.getElementById("pageContent");
  setTopbarTitle("◆ SMART SCREEN · 智能选股");
  ct.innerHTML='<div class="loading">加载选股因子面板</div>';
  var r=await api("/api/screen/meta");
  if(!r.success){ct.innerHTML='<div class="empty-hint">因子元数据加载失败: '+r.error+'</div>';return}
  SCREEN_STATE.meta=r.data;
  SCREEN_STATE.groups=r.data.groups||[];
  SCREEN_STATE.fields=r.data.fields||[];
  SCREEN_STATE.columns=r.data.columns||[];
  SCREEN_STATE.columnMap={};
  SCREEN_STATE.columns.forEach(function(c){SCREEN_STATE.columnMap[c.key]=c});
  SCREEN_STATE.activeColumns=(r.data.default_columns||[]).slice();
  SCREEN_STATE.industries=r.data.industries||[];
  SCREEN_STATE.percentileWindows=r.data.percentile_windows||[];
  SCREEN_STATE.collapsed={};
  SCREEN_DEFAULT_COLLAPSED.forEach(function(g){SCREEN_STATE.collapsed[g]=true});
  if(SCREEN_STATE.percentileWindows.length&&!SCREEN_STATE.percentileWindows.some(function(w){return w.key===SCREEN_STATE.pctWindow})){
    SCREEN_STATE.pctWindow=SCREEN_STATE.percentileWindows[0].key;
  }
  // 默认带上当前窗口的估值百分位列
  SCREEN_STATE.fields.forEach(function(f){
    if(!f.windowed||!f.targets)return;
    var col=f.targets[SCREEN_STATE.pctWindow];
    if(col&&SCREEN_STATE.activeColumns.indexOf(col)<0)SCREEN_STATE.activeColumns.push(col);
  });
  renderScreenLayout();
  await doScreen();
}

function renderScreenLayout(){
  var ct=document.getElementById("pageContent");
  ct.innerHTML=
    '<div class="screen-layout">'+
      '<div class="panel screen-filter-panel">'+
        '<div class="panel-header">'+
          '<span class="title">筛选条件</span>'+
          '<span class="info" id="screenActiveInfo">0 个条件</span>'+
        '</div>'+
        '<div class="screen-filter-top">'+
          '<div class="sf-item"><span class="tb-label">关键字</span>'+
            '<input class="ctrl-input" id="fKeyword" placeholder="代码 / 名称" oninput="onFilterChange()"></div>'+
          '<div class="sf-item"><span class="tb-label">行业</span>'+
            '<select class="ctrl-input" id="fIndustry" onchange="onFilterChange()"><option value="">全部行业</option>'+
              SCREEN_STATE.industries.map(function(i){return '<option value="'+i+'">'+i+'</option>'}).join("")+
            '</select></div>'+
          '<div class="sf-item"><span class="tb-label">估值分位窗口</span>'+
            '<select class="ctrl-input" id="fPctWindow" onchange="onPctWindowChange(this.value)">'+
              (SCREEN_STATE.percentileWindows||[]).map(function(w){
                return '<option value="'+w.key+'"'+(w.key===SCREEN_STATE.pctWindow?" selected":"")+'>'+w.label+'</option>';
              }).join("")+
            '</select></div>'+
          '<label class="ffield fflag sf-check"><input type="checkbox" id="fExcludeST" onchange="onFilterChange()"><span>排除 ST / 退市风险股</span></label>'+
        '</div>'+
        '<div class="screen-presets">'+
          '<span class="tb-label">快捷策略</span>'+
          Object.keys(SCREEN_PRESETS).map(function(k){
            return '<button class="btn btn-outline btn-sm preset-btn" onclick="applyPreset(\''+k+'\')">'+SCREEN_PRESETS[k].label+'</button>';
          }).join("")+
          '<button class="btn btn-outline btn-sm" style="margin-left:auto" onclick="toggleAllGroups(true)">展开全部</button>'+
          '<button class="btn btn-outline btn-sm" onclick="toggleAllGroups(false)">收起全部</button>'+
        '</div>'+
        '<div class="panel-body screen-filter-grid" id="screenFilterBody"></div>'+
        '<div class="screen-actions">'+
          '<button class="btn btn-outline btn-sm" onclick="resetScreen()">重置条件</button>'+
          '<button class="btn btn-glow btn-sm" onclick="doScreen()">▶ 执行筛选</button>'+
          '<span class="screen-hint">改条件后自动筛选,也可点右侧按钮手动执行</span>'+
        '</div>'+
      '</div>'+
      '<div class="panel screen-result-panel">'+
        '<div class="panel-header">'+
          '<span class="title">筛选结果</span>'+
          '<span class="info" id="screenInfo">—</span>'+
        '</div>'+
        '<div class="screen-toolbar">'+
          '<div class="tb-group"><span class="tb-label">排序</span>'+
            '<select id="fSort" class="ctrl-input ctrl-sel" onchange="onSortChange(this.value)"></select>'+
            '<button class="btn btn-outline btn-sm" id="btnSortDir" onclick="toggleSortDir()">↓ 降序</button>'+
          '</div>'+
          '<div class="tb-group"><span class="tb-label">每页</span>'+
            '<select id="fLimit" class="ctrl-input ctrl-sel" onchange="onLimitChange(this.value)">'+
              '<option value="50">50</option><option value="100">100</option><option value="200">200</option><option value="500">500</option>'+
            '</select>'+
          '</div>'+
          '<div class="tb-group">'+
            '<button class="btn btn-outline btn-sm" onclick="toggleColPicker()">▤ 显示列</button>'+
            '<button class="btn btn-outline btn-sm" onclick="exportScreenCsv()">⇩ 导出 CSV</button>'+
          '</div>'+
          '<span class="screen-hint">点击任意一行查看该股 K 线与详细指标</span>'+
        '</div>'+
        '<div id="screenSummary" class="screen-summary"></div>'+
        '<div class="panel-body" style="padding:0">'+
          '<div id="screenResults" class="table-wrap"><div class="empty-hint">加载中…</div></div>'+
        '</div>'+
      '</div>'+
    '</div>'+
    '<div class="col-picker" id="colPicker"></div>'+
    '<div class="drawer-overlay" id="drawerOverlay" onclick="closeStockDetail()"></div>'+
    '<div class="drawer" id="stockDrawer"></div>';
  renderScreenSide();
  renderScreenSortOptions();
  renderColPicker();
}

function renderScreenSide(){
  var body=document.getElementById("screenFilterBody");
  if(!body)return;
  body.innerHTML=SCREEN_STATE.groups.map(renderScreenGroup).join("");
  // 重绘后把用户已填的条件与额外筛选项还原回去(覆盖率回填会触发重绘)
  applyScreenInputs();
}

function renderScreenGroup(g){
  var fields=SCREEN_STATE.fields.filter(function(f){return f.group===g.key});
  if(!fields.length)return "";
  var collapsed=SCREEN_STATE.collapsed[g.key]?" collapsed":"";
  return '<div class="fgroup'+collapsed+'" data-group="'+g.key+'">'+
    '<div class="fgroup-head" onclick="toggleFilterGroup(\''+g.key+'\')">'+
      '<span class="fgroup-icon">'+g.icon+'</span>'+
      '<span class="fgroup-title">'+g.label+'</span>'+
      '<span class="fgroup-count" id="fc-'+g.key+'"></span>'+
      '<span class="fgroup-arrow">▾</span>'+
    '</div>'+
    '<div class="fgroup-body" id="fb-'+g.key+'">'+fields.map(renderScreenField).join("")+'</div>'+
  '</div>';
}

function readScreenInputs(){
  var st={range:{},flag:{}};
  SCREEN_STATE.fields.forEach(function(f){
    if(f.type==="flag"){
      var el=document.getElementById("ff-"+f.key);
      if(el)st.flag[f.key]=el.checked;
      return;
    }
    var lo=document.getElementById("ff-"+f.key+"-min"),hi=document.getElementById("ff-"+f.key+"-max");
    st.range[f.key]={min:lo&&lo.value!==""?lo.value:"",max:hi&&hi.value!==""?hi.value:""};
  });
  var kw=document.getElementById("fKeyword");
  var ind=document.getElementById("fIndustry");
  var stk=document.getElementById("fExcludeST");
  st.keyword=kw?kw.value:"";
  st.industry=ind?ind.value:"";
  st.excludeST=stk?stk.checked:false;
  return st;
}

function applyScreenInputs(){
  var st=SCREEN_STATE.inputs;
  if(!st)return;
  SCREEN_STATE.fields.forEach(function(f){
    if(f.type==="flag"){
      var el=document.getElementById("ff-"+f.key);
      if(el&&st.flag&&st.flag[f.key]!==undefined)el.checked=!!st.flag[f.key];
      return;
    }
    var r=st.range&&st.range[f.key];
    if(!r)return;
    var lo=document.getElementById("ff-"+f.key+"-min"),hi=document.getElementById("ff-"+f.key+"-max");
    if(lo)lo.value=r.min;
    if(hi)hi.value=r.max;
  });
  var kw=document.getElementById("fKeyword");
  var ind=document.getElementById("fIndustry");
  var stk=document.getElementById("fExcludeST");
  if(kw)kw.value=st.keyword||"";
  if(ind)ind.value=st.industry||"";
  if(stk)stk.checked=!!st.excludeST;
}

function renderScreenGroup(g){
  var fields=SCREEN_STATE.fields.filter(function(f){return f.group===g.key});
  if(!fields.length)return "";
  var collapsed=SCREEN_STATE.collapsed[g.key]?" collapsed":"";
  return '<div class="fgroup'+collapsed+'" data-group="'+g.key+'">'+
    '<div class="fgroup-head" onclick="toggleFilterGroup(\''+g.key+'\')">'+
      '<span class="fgroup-icon">'+g.icon+'</span>'+
      '<span class="fgroup-title">'+g.label+'</span>'+
      '<span class="fgroup-count" id="fc-'+g.key+'"></span>'+
      '<span class="fgroup-arrow">▾</span>'+
    '</div>'+
    '<div class="fgroup-body" id="fb-'+g.key+'">'+fields.map(renderScreenField).join("")+'</div>'+
  '</div>';
}

function renderScreenField(f){
  var target=screenFieldTarget(f);
  var cov=SCREEN_STATE.coverage?SCREEN_STATE.coverage[target]:null;
  var noData=(cov!==undefined&&cov!==null&&cov<0.5);
  var hint=f.hint?('<i class="fhint" title="'+f.hint+'">?</i>'):"";
  if(f.type==="flag"){
    return '<label class="ffield fflag"><input type="checkbox" id="ff-'+f.key+'" onchange="onFilterChange()">'+
      '<span>'+f.label+'</span>'+hint+'</label>';
  }
  var dis=noData?" disabled":"";
  var covTip=noData?(' title="该指标暂无数据(覆盖率 '+(cov===null||cov===undefined?'0':cov)+'%)"'):"";
  return '<div class="ffield"'+covTip+'>'+
    '<div class="ff-label">'+f.label+(f.unit?'<span class="ff-unit">'+f.unit+'</span>':"")+hint+'</div>'+
    '<div class="ff-inputs">'+
      '<input class="ctrl-input" type="number" step="'+(f.step||1)+'" placeholder="下限" id="ff-'+f.key+'-min" oninput="onFilterChange()"'+dis+'>'+
      '<span class="ff-sep">~</span>'+
      '<input class="ctrl-input" type="number" step="'+(f.step||1)+'" placeholder="上限" id="ff-'+f.key+'-max" oninput="onFilterChange()"'+dis+'>'+
    '</div>'+
    '<div class="ff-warn" id="fw-'+f.key+'"'+(noData?"":" style=\"display:none\"")+'>暂无数据</div>'+
  '</div>';
}

// 覆盖率回填后:没有数据的指标置灰(而不是重绘左栏,避免打断正在输入的用户)
function applyCoverageState(){
  SCREEN_STATE.fields.forEach(function(f){
    if(f.type==="flag")return;
    var target=screenFieldTarget(f);
    var cov=SCREEN_STATE.coverage[target];
    var noData=(cov!==undefined&&cov!==null&&cov<0.5);
    ["min","max"].forEach(function(bound){
      var el=document.getElementById("ff-"+f.key+"-"+bound);
      if(el)el.disabled=noData;
    });
    var warn=document.getElementById("fw-"+f.key);
    if(warn)warn.style.display=noData?"block":"none";
  });
}

function renderScreenSortOptions(){
  var sel=document.getElementById("fSort");
  if(!sel)return;
  var opts=SCREEN_STATE.columns.filter(function(c){return c.type!=="text"||["code","name","industry"].indexOf(c.key)>=0});
  sel.innerHTML=opts.map(function(c){
    return '<option value="'+c.key+'"'+(c.key===SCREEN_STATE.sort?" selected":"")+'>'+c.label+'</option>';
  }).join("");
}

function renderColPicker(){
  var box=document.getElementById("colPicker");
  if(!box)return;
  var groups={};
  SCREEN_STATE.columns.forEach(function(c){
    var g=c.group==="base"?"base":(c.group||"other");
    (groups[g]=groups[g]||[]).push(c);
  });
  var labels={base:"基础行情",valuation:"估值与规模",financial:"财报基本面",trend:"均线与趋势",
    momentum:"动量与区间收益",oscillator:"摆动指标",volume:"量能与波动",other:"其它"};
  box.innerHTML='<div class="col-picker-head">显示列 <button class="btn btn-outline btn-sm" onclick="toggleColPicker()">×</button></div>'+
    '<div class="col-picker-body">'+
    Object.keys(groups).map(function(g){
      return '<div class="col-group"><div class="col-group-title">'+(labels[g]||g)+'</div>'+
        groups[g].map(function(c){
          var on=SCREEN_STATE.activeColumns.indexOf(c.key)>=0;
          return '<label class="col-item"><input type="checkbox" '+(on?"checked":"")+' onchange="toggleColumn(\''+c.key+'\',this.checked)"><span>'+screenColTitle(c)+'</span></label>';
        }).join("")+
      '</div>';
    }).join("")+
    '<div class="col-picker-foot"><button class="btn btn-outline btn-sm" onclick="resetColumns()">恢复默认</button></div>'+
    '</div>';
}

function toggleColumn(key,on){
  var idx=SCREEN_STATE.activeColumns.indexOf(key);
  if(on&&idx<0)SCREEN_STATE.activeColumns.push(key);
  if(!on&&idx>=0)SCREEN_STATE.activeColumns.splice(idx,1);
  doScreen();
}

function resetColumns(){
  SCREEN_STATE.activeColumns=(SCREEN_STATE.meta&&SCREEN_STATE.meta.default_columns||[]).slice();
  renderColPicker();
  doScreen();
}

function toggleColPicker(){
  var box=document.getElementById("colPicker");
  if(box)box.classList.toggle("show");
}

function toggleFilterGroup(key){
  SCREEN_STATE.collapsed[key]=!SCREEN_STATE.collapsed[key];
  var g=document.querySelector('.fgroup[data-group="'+key+'"]');
  if(g)g.classList.toggle("collapsed");
}

function toggleAllGroups(expand){
  SCREEN_STATE.groups.forEach(function(g){
    SCREEN_STATE.collapsed[g.key]=!expand;
    var box=document.querySelector('.fgroup[data-group="'+g.key+'"]');
    if(box)box.classList.toggle("collapsed",!expand);
  });
}

function applyPreset(key){
  var p=SCREEN_PRESETS[key];
  if(!p)return;
  // 先清空所有条件,再套用预设
  SCREEN_STATE.fields.forEach(function(f){
    if(f.type==="flag"){
      var el=document.getElementById("ff-"+f.key);
      if(el)el.checked=false;
    }else{
      var lo=document.getElementById("ff-"+f.key+"-min"),hi=document.getElementById("ff-"+f.key+"-max");
      if(lo)lo.value="";if(hi)hi.value="";
    }
  });
  Object.keys(p.filters).forEach(function(fk){
    var spec=p.filters[fk];
    if(spec.flag!==undefined){
      var el=document.getElementById("ff-"+fk);
      if(el)el.checked=!!spec.flag;
    }else{
      var lo=document.getElementById("ff-"+fk+"-min"),hi=document.getElementById("ff-"+fk+"-max");
      if(lo&&spec.min!==undefined)lo.value=spec.min;
      if(hi&&spec.max!==undefined)hi.value=spec.max;
    }
  });
  SCREEN_STATE.inputs=readScreenInputs();
  updateScreenCounters();
  // 预设涉及的指标分组自动展开,否则用户看不到到底设了哪些条件
  SCREEN_STATE.groups.forEach(function(g){
    var touched=SCREEN_STATE.fields.some(function(f){
      if(f.group!==g.key)return false;
      if(f.type==="flag"){
        var el=document.getElementById("ff-"+f.key);
        return el&&el.checked;
      }
      var lo=document.getElementById("ff-"+f.key+"-min"),hi=document.getElementById("ff-"+f.key+"-max");
      return (lo&&lo.value!=="")||(hi&&hi.value!=="");
    });
    if(!touched)return;
    SCREEN_STATE.collapsed[g.key]=false;
    var box=document.querySelector('.fgroup[data-group="'+g.key+'"]');
    if(box)box.classList.remove("collapsed");
  });
  SCREEN_STATE.presetLabel=p.label;
  doScreen();
}

function resetScreen(){
  SCREEN_STATE.fields.forEach(function(f){
    if(f.type==="flag"){
      var el=document.getElementById("ff-"+f.key);
      if(el)el.checked=false;
    }else{
      var lo=document.getElementById("ff-"+f.key+"-min"),hi=document.getElementById("ff-"+f.key+"-max");
      if(lo)lo.value="";if(hi)hi.value="";
    }
  });
  var kw=document.getElementById("fKeyword");if(kw)kw.value="";
  var ind=document.getElementById("fIndustry");if(ind)ind.value="";
  var st=document.getElementById("fExcludeST");if(st)st.checked=false;
  SCREEN_STATE.presetLabel="";
  SCREEN_STATE.inputs=readScreenInputs();
  updateScreenCounters();
  doScreen();
}

function collectScreenFilters(){
  var filters={};
  var count=0;
  SCREEN_STATE.fields.forEach(function(f){
    if(f.type==="flag"){
      var el=document.getElementById("ff-"+f.key);
      if(el&&el.checked){filters[screenFieldTarget(f)]={flag:true};count++}
      return;
    }
    var lo=document.getElementById("ff-"+f.key+"-min"),hi=document.getElementById("ff-"+f.key+"-max");
    var min=lo&&lo.value!==""?Number(lo.value):null;
    var max=hi&&hi.value!==""?Number(hi.value):null;
    if(min!==null||max!==null){filters[screenFieldTarget(f)]={min:min,max:max};count++}
  });
  return {filters:filters,count:count};
}

function onPctWindowChange(v){
  SCREEN_STATE.pctWindow=v;
  // 结果表里跟着换成当前窗口的百分位列
  SCREEN_STATE.fields.forEach(function(f){
    if(!f.windowed||!f.targets)return;
    Object.keys(f.targets).forEach(function(w){
      var col=f.targets[w];
      var idx=SCREEN_STATE.activeColumns.indexOf(col);
      if(w===v){if(idx<0)SCREEN_STATE.activeColumns.push(col)}
      else if(idx>=0)SCREEN_STATE.activeColumns.splice(idx,1);
    });
  });
  renderColPicker();
  applyCoverageState();
  doScreen();
}

function onFilterChange(){
  SCREEN_STATE.inputs=readScreenInputs();
  SCREEN_STATE.presetLabel="";   // 手动改动后就不再显示"快捷策略"标识
  updateScreenCounters();
  // 防抖自动筛选:停止输入 400ms 后自动跑一次(按钮仍可手动触发)
  if(SCREEN_STATE.timer)clearTimeout(SCREEN_STATE.timer);
  SCREEN_STATE.timer=setTimeout(function(){doScreen()},400);
}

function updateScreenCounters(){
  var info=document.getElementById("screenActiveInfo");
  if(info)info.textContent=SCREEN_STATE.presetLabel?("快捷: "+SCREEN_STATE.presetLabel):(collectScreenFilters().count+" 个条件");
  var groups={};
  SCREEN_STATE.fields.forEach(function(f){
    if(f.type==="flag"){
      var el=document.getElementById("ff-"+f.key);
      if(el&&el.checked)groups[f.group]=(groups[f.group]||0)+1;
    }else{
      var lo=document.getElementById("ff-"+f.key+"-min"),hi=document.getElementById("ff-"+f.key+"-max");
      if((lo&&lo.value!=="")||(hi&&hi.value!==""))groups[f.group]=(groups[f.group]||0)+1;
    }
  });
  SCREEN_STATE.groups.forEach(function(g){
    var el=document.getElementById("fc-"+g.key);
    if(el){el.textContent=groups[g.key]?groups[g.key]+" 项":"";el.classList.toggle("on",!!groups[g.key])}
  });
}

function onSortChange(v){SCREEN_STATE.sort=v;SCREEN_STATE.ascending=false;updateSortDirBtn();doScreen()}
function toggleSortDir(){SCREEN_STATE.ascending=!SCREEN_STATE.ascending;updateSortDirBtn();doScreen()}
function updateSortDirBtn(){
  var b=document.getElementById("btnSortDir");
  if(b)b.textContent=SCREEN_STATE.ascending?"↑ 升序":"↓ 降序";
}
function onLimitChange(v){SCREEN_STATE.limit=Number(v);doScreen()}

function fmtCell(key,v,meta){
  if(v===null||v===undefined||v==="")return {text:"-",cls:""};
  if(key==="change_pct")return {text:(v>0?"+":"")+fmt(v,2)+"%",cls:v>0?"up":v<0?"down":""};
  if(meta&&meta.display==="bool")return {text:v?"是":"否",cls:v?"up":""};
  if(key==="volume")return {text:fmt(v/10000,1),cls:""};
  if(key==="amount")return {text:fmt(v/1e8,2),cls:""};
  if(meta&&meta.scale&&meta.scale!==1)return {text:fmt(v*meta.scale,meta.digits||2),cls:""};
  if(meta&&meta.display==="percent")return {text:fmt(v,meta.digits==null?2:meta.digits)+"%",cls:""};
  if(meta&&(meta.display==="number"||meta.type==="number"))return {text:fmt(v,meta.digits==null?2:meta.digits),cls:""};
  return {text:String(v),cls:""};
}

function screenColTitle(c){
  if(c.type==="text"||c.type==="flag")return c.label;
  return c.unit?c.label+"("+c.unit+")":c.label;
}

async function doScreen(){
  var box=document.getElementById("screenResults");
  if(!box)return;
  var c=collectScreenFilters();
  var kw=document.getElementById("fKeyword");
  var ind=document.getElementById("fIndustry");
  var st=document.getElementById("fExcludeST");
  var body={
    filters:c.filters,
    sort:SCREEN_STATE.sort,
    ascending:SCREEN_STATE.ascending,
    limit:SCREEN_STATE.limit,
    columns:SCREEN_STATE.activeColumns,
    keyword:kw?kw.value.trim():"",
    industries:(ind&&ind.value)?[ind.value]:[],
    exclude_st:st?st.checked:false
  };
  box.innerHTML='<div class="loading">筛选中</div>';
  var r=await api("/api/screen",{method:"POST",body:JSON.stringify(body)});
  if(!r.success){box.innerHTML='<div class="empty-hint" style="color:var(--neon-pink)">筛选失败: '+r.error+'</div>';return}
  SCREEN_STATE.coverage=r.data.coverage||{};
  SCREEN_STATE.lastData=r.data;
  SCREEN_STATE.total=r.data.total_matches;
  renderScreenSummary(r.data);
  renderScreenTable(r.data);
  // 覆盖率回填:置灰没有数据的指标(不重绘左栏,避免打断正在输入的用户)
  applyCoverageState();
  updateScreenCounters();
}

function renderScreenSummary(d){
  var el=document.getElementById("screenSummary");
  if(!el)return;
  el.innerHTML=
    '<div class="sum-item"><span class="sum-k">匹配</span><span class="sum-v count-badge">'+d.total_matches+'</span><span class="sum-u">只</span></div>'+
    '<div class="sum-item"><span class="sum-k">全市场</span><span class="sum-v">'+(d.universe||0)+'</span><span class="sum-u">只</span></div>'+
    '<div class="sum-item"><span class="sum-k">耗时</span><span class="sum-v">'+fmt(d.build_seconds||0,2)+'s</span></div>';
  var info=document.getElementById("screenInfo");
  if(info)info.innerHTML='交易日 <span style="color:var(--text)">'+(d.trade_date||"-")+'</span>';
}

function renderScreenTable(d){
  var box=document.getElementById("screenResults");
  if(!box)return;
  if(!d.results.length){
    box.innerHTML='<div class="empty-hint">没有符合条件的股票,试试放宽条件或换个快捷策略</div>';
    return;
  }
  var cols=SCREEN_STATE.activeColumns.filter(function(k){return SCREEN_STATE.columnMap[k]});
  var head='<tr>'+cols.map(function(k){
    var c=SCREEN_STATE.columnMap[k];
    var sorted=SCREEN_STATE.sort===k;
    var arrow=sorted?(SCREEN_STATE.ascending?"↑":"↓"):"▾";
    return '<th class="sortable'+(sorted?" sorted":"")+'" onclick="sortByColumn(\''+k+'\')">'+screenColTitle(c)+
      '<span class="arrow">'+arrow+'</span></th>';
  }).join("")+'</tr>';
  var body=d.results.map(function(row){
    return '<tr class="clickable" onclick="openStockDetail(\''+row.code+'\')">'+cols.map(function(k){
      var c=SCREEN_STATE.columnMap[k];
      var f=fmtCell(k,row[k],c);
      var cls=f.cls;
      if(k==="code")cls+=" code";
      if(k==="name")cls+=" name";
      return '<td class="'+cls+'">'+f.text+'</td>';
    }).join("")+'</tr>';
  }).join("");
  box.innerHTML='<table class="data-table sticky nowrap"><thead>'+head+'</thead><tbody>'+body+'</tbody></table>';
}

// ============ 个股详情抽屉(K 线 + 指标) ============
function openStockDetail(code){
  var drawer=document.getElementById("stockDrawer");
  if(!drawer)return;
  var overlay=document.getElementById("drawerOverlay");
  if(overlay)overlay.classList.add("show");
  drawer.innerHTML='<div class="drawer-head"><span class="drawer-title">加载中…</span>'+
    '<button class="btn btn-outline btn-sm" onclick="closeStockDetail()">× 关闭</button></div>'+
    '<div class="drawer-body"><div class="loading">读取行情与指标</div></div>';
  drawer.classList.add("show");
  api("/api/stock/detail?code="+encodeURIComponent(code)+"&bars=180").then(function(r){
    if(!r.success){
      drawer.querySelector(".drawer-body").innerHTML='<div class="empty-hint" style="color:var(--neon-pink)">加载失败: '+r.error+'</div>';
      return;
    }
    renderStockDetail(r.data);
  });
}

function closeStockDetail(){
  var drawer=document.getElementById("stockDrawer");
  if(drawer)drawer.classList.remove("show");
  var overlay=document.getElementById("drawerOverlay");
  if(overlay)overlay.classList.remove("show");
}

function renderStockDetail(d){
  var drawer=document.getElementById("stockDrawer");
  var f=d.factors||{};
  var basic=d.basic||{};
  var pctWindow=SCREEN_STATE.pctWindow;
  var pePct=f["pe_pct_"+pctWindow];
  var pbPct=f["pb_pct_"+pctWindow];
  var meta=SCREEN_STATE.columnMap;

  function box(label,value,sub){
    return '<div class="metric-box"><div class="k">'+label+'</div><div class="v">'+value+'</div>'+
      (sub?'<div class="s">'+sub+'</div>':"")+'</div>';
  }
  function num(v,digits,unit){
    if(v===null||v===undefined||v==="")return "-";
    return fmt(v,digits===undefined?2:digits)+(unit||"");
  }
  function pctCell(v){
    if(v===null||v===undefined||v==="")return "-";
    return fmt(v,1)+"%";
  }

  drawer.innerHTML=
    '<div class="drawer-head">'+
      '<span class="drawer-title">'+d.name+' <span style="color:var(--text-dim)">'+d.code+'</span>'+
        (d.industry?' <span class="mini-tag">'+d.industry+'</span>':"")+'</span>'+
      '<div style="display:flex;gap:.5rem;align-items:center">'+
        '<span class="dt-price">'+(f.price!==undefined&&f.price!==null?fmt(f.price,2):"-")+
          ' <span class="'+(f.change_pct>0?"up":f.change_pct<0?"down":"")+'">'+
          (f.change_pct!==undefined&&f.change_pct!==null?chgSign(f.change_pct)+"%":"")+'</span></span>'+
        '<button class="btn btn-outline btn-sm" onclick="addStockToWatchlist(\''+d.code+'\',\''+d.name+'\')">+ 自选</button>'+
        '<button class="btn btn-outline btn-sm" onclick="closeStockDetail()">× 关闭</button>'+
      '</div>'+
    '</div>'+
    '<div class="drawer-body">'+
      '<div class="kline-wrap">'+
        '<div class="kline-toolbar">'+
          '<span class="tb-label">K 线</span>'+
          '<span class="kline-legend"><i style="background:var(--neon-cyan)"></i>MA5</span>'+
          '<span class="kline-legend"><i style="background:var(--neon-amber)"></i>MA20</span>'+
          '<span class="kline-legend"><i style="background:var(--neon-purple)"></i>MA60</span>'+
          '<span class="kline-tip" id="klineTip"></span>'+
        '</div>'+
        '<div id="klineBox" class="kline-box"></div>'+
      '</div>'+
      '<div class="dt-section">估值与规模</div>'+
      '<div class="metric-grid">'+
        box("PE(TTM)",num(f.pe_ttm,2),"负值代表亏损")+
        box("PB",num(f.pb,2))+
        box("盈利收益率 EP",num(f.ep,2),"%")+
        box("PE 历史百分位",pctCell(pePct),SCREEN_STATE.percentileWindows&&SCREEN_STATE.percentileWindows.length?
          (SCREEN_STATE.percentileWindows.filter(function(w){return w.key===pctWindow})[0]||{}).label:"")+
        box("PB 历史百分位",pctCell(pbPct),"")+
        box("总市值",num(f.total_mv_yi,0),"亿元")+
        box("流通市值",num(f.circ_mv_yi,0),"亿元")+
        box("换手率",num(f.turnover_rate,2),"%")+
      '</div>'+
      '<div class="dt-section">财报基本面'+(f.report_date?'<span class="mini-tag">报告期 '+f.report_date+'</span>':"")+'</div>'+
      '<div class="metric-grid">'+
        box("ROE",num(f.roe,2),"%")+
        box("营收同比",num(f.yoy_revenue,2),"%")+
        box("净利润同比",num(f.yoy_net_profit,2),"%")+
        box("销售毛利率",num(f.gross_margin,2),"%")+
        box("净利率",num(f.net_margin,2),"%")+
        box("每股收益 EPS",num(f.eps,2),"元")+
      '</div>'+
      '<div class="dt-section">技术面</div>'+
      '<div class="metric-grid">'+
        box("均线多头排列",f.ma_bull?"是":"否","MA5&gt;10&gt;20&gt;60")+
        box("MA20 乖离率",num(f.bias_ma20,2),"%")+
        box("20 日涨跌幅",num(f.chg_20,2),"%")+
        box("60 日涨跌幅",num(f.chg_60,2),"%")+
        box("RSI(12)",num(f.rsi_12,2))+
        box("MACD 柱",num(f.macd_hist,4))+
        box("KDJ K / D / J",num(f.kdj_k,1)+" / "+num(f.kdj_d,1)+" / "+num(f.kdj_j,1))+
        box("量比",num(f.vol_ratio,2))+
        box("年化波动率(20日)",num(f.vol_annual_20,2),"%")+
        box("60 日最大回撤",num(f.max_dd_60,2),"%")+
        box("距 60 日高点回撤",num(f.dd_60,2),"%")+
      '</div>'+
      '<div class="dt-section">基本信息</div>'+
      '<div class="metric-grid">'+
        box("所属行业",basic.industry||d.industry||"-")+
        box("上市日期",basic.list_date||"-")+
        box("上市状态",basic.status||f.status||"-")+
        box("最新价",num(f.price,2),"元")+
      '</div>'+
    '</div>';
  drawKline("klineBox",d.kline,d.ma);
}

function drawKline(boxId,kline,ma){
  var box=document.getElementById(boxId);
  if(!box||!kline||!kline.length){if(box)box.innerHTML='<div class="empty-hint">暂无行情</div>';return}
  var W=box.clientWidth||900,H=330;
  var padL=8,padR=58,padT=10,padB=18;
  var priceH=Math.round(H*0.70),volH=H-priceH-40;
  var n=kline.length;
  var innerW=W-padL-padR,innerH=priceH-padT;
  var step=innerW/n,bodyW=Math.max(1.5,Math.min(step*0.62,14));

  // 价格范围(含均线)
  var lo=Infinity,hi=-Infinity;
  kline.forEach(function(k){
    if(k.low<lo)lo=k.low; if(k.high>hi)hi=k.high;
  });
  ["ma5","ma20","ma60"].forEach(function(key){
    (ma[key]||[]).forEach(function(v){
      if(v===null||v===undefined)return;
      if(v<lo)lo=v; if(v>hi)hi=v;
    });
  });
  if(!isFinite(lo)||!isFinite(hi)){lo=0;hi=1}
  var pad=(hi-lo)*0.06||1;
  lo-=pad;hi+=pad;
  var maxVol=0;
  kline.forEach(function(k){if(k.volume>maxVol)maxVol=k.volume});
  if(maxVol<=0)maxVol=1;

  function px(i){return padL+step*i+step/2}
  function py(v){return padT+innerH-(v-lo)/(hi-lo)*innerH}
  var volBase=padT+innerH+24;
  function vy(v){return volBase+(volH-(v/maxVol)*volH)}

  var parts=[];
  // 网格 + 价格刻度
  for(var g=0;g<=4;g++){
    var y=padT+innerH/4*g;
    var val=hi-(hi-lo)/4*g;
    parts.push('<line x1="'+padL+'" y1="'+y+'" x2="'+(W-padR)+'" y2="'+y+'" stroke="rgba(255,255,255,.05)"/>');
    parts.push('<text x="'+(W-padR+6)+'" y="'+(y+3)+'" class="k-axis">'+fmt(val,2)+'</text>');
  }
  // K 线
  kline.forEach(function(k,i){
    var color=k.close>=k.open?"var(--neon-green)":"var(--neon-pink)";
    var x=px(i);
    parts.push('<line x1="'+x+'" y1="'+py(k.high)+'" x2="'+x+'" y2="'+py(k.low)+'" stroke="'+color+'" stroke-width="1"/>');
    var y1=py(k.open),y2=py(k.close);
    var top=Math.min(y1,y2),h=Math.max(1.2,Math.abs(y2-y1));
    parts.push('<rect x="'+(x-bodyW/2)+'" y="'+top+'" width="'+bodyW+'" height="'+h+'" fill="'+color+'"/>');
    var vTop=vy(k.volume),vH=Math.max(1,(padT+innerH+22+volH)-vTop);
    parts.push('<rect x="'+(x-bodyW/2)+'" y="'+vTop+'" width="'+bodyW+'" height="'+vH+'" fill="'+color+'" opacity=".55"/>');
  });
  // 均线
  var maColors={ma5:"var(--neon-cyan)",ma20:"var(--neon-amber)",ma60:"var(--neon-purple)"};
  ["ma5","ma20","ma60"].forEach(function(key){
    var series=ma[key]||[];
    var pts=[],started=false;
    series.forEach(function(v,i){
      if(v===null||v===undefined){started=false;return}
      pts.push((started?"L":"M")+px(i)+" "+py(v));
      started=true;
    });
    if(pts.length>1)parts.push('<path d="'+pts.join(" ")+'" fill="none" stroke="'+maColors[key]+'" stroke-width="1.2"/>');
  });
  // 日期刻度(每 6 根标一个)
  for(var d=0;d<n;d+=Math.max(1,Math.floor(n/6))){
    parts.push('<text x="'+px(d)+'" y="'+(H-4)+'" class="k-axis" text-anchor="middle">'+kline[d].date.slice(5)+'</text>');
  }
  // 交互层:十字光标 + tooltip
  parts.push('<g id="klineHover" style="display:none">'+
    '<line id="klineVL" y1="'+padT+'" y2="'+volBase+'" stroke="rgba(0,229,255,.5)" stroke-dasharray="3,3"/>'+
    '<rect id="klineHL" x="'+padL+'" y="'+padT+'" width="'+innerW+'" height="1" fill="rgba(0,229,255,.5)"/>'+
    '<circle id="klineDot" r="3" fill="var(--neon-cyan)"/>'+
    '</g>');
  parts.push('<rect id="klineHit" x="'+padL+'" y="'+padT+'" width="'+innerW+'" height="'+(volBase+volH)+'" fill="transparent"/>');

  box.innerHTML='<svg id="klineSvg" width="'+W+'" height="'+H+'" viewBox="0 0 '+W+' '+H+'">'+
    parts.join("")+'</svg>';

  // hover 事件
  var svg=document.getElementById("klineSvg");
  var hit=document.getElementById("klineHit");
  var group=document.getElementById("klineHover");
  var vline=document.getElementById("klineVL");
  var hline=document.getElementById("klineHL");
  var dot=document.getElementById("klineDot");
  var tip=document.getElementById("klineTip");
  hit.addEventListener("mousemove",function(ev){
    var rect=svg.getBoundingClientRect();
    var x=ev.clientX-rect.left;
    var idx=Math.max(0,Math.min(n-1,Math.floor((x-padL)/step)));
    var k=kline[idx];
    group.style.display="block";
    vline.setAttribute("x1",px(idx));vline.setAttribute("x2",px(idx));
    hline.setAttribute("y1",py(k.close));hline.setAttribute("y2",py(k.close));
    dot.setAttribute("cx",px(idx));dot.setAttribute("cy",py(k.close));
    var cls=k.close>=k.open?"up":"down";
    tip.innerHTML=k.date+' &nbsp; 开 <span class="'+cls+'">'+fmt(k.open,2)+'</span>'+
      ' 高 '+fmt(k.high,2)+' 低 '+fmt(k.low,2)+
      ' 收 <span class="'+cls+'">'+fmt(k.close,2)+'</span>'+
      ' 量 '+fmt(k.volume,0)+'手';
  });
  hit.addEventListener("mouseleave",function(){group.style.display="none";tip.innerHTML=""});
}

async function addStockToWatchlist(code,name){
  var r=await api("/api/watchlist",{method:"POST",body:JSON.stringify({code:code,name:name})});
  if(r.success)showToast(code+" 已加入自选");
  else showToast(r.error||"加入自选失败",true);
}

function sortByColumn(key){
  if(SCREEN_STATE.sort===key){SCREEN_STATE.ascending=!SCREEN_STATE.ascending}
  else{SCREEN_STATE.sort=key;SCREEN_STATE.ascending=false}
  updateSortDirBtn();
  var sel=document.getElementById("fSort");if(sel)sel.value=key;
  doScreen();
}

function exportScreenCsv(){
  var d=SCREEN_STATE.lastData;
  if(!d||!d.results.length){showToast("没有可导出的结果",true);return}
  var c=collectScreenFilters();
  var kw=document.getElementById("fKeyword");
  var ind=document.getElementById("fIndustry");
  var st=document.getElementById("fExcludeST");
  // 走服务端导出:浏览器直接下载 CSV,避免 blob 在部分沙箱里被拦截
  var params=new URLSearchParams();
  params.set("filters",JSON.stringify(c.filters));
  params.set("sort",SCREEN_STATE.sort);
  params.set("ascending",SCREEN_STATE.ascending?"1":"0");
  params.set("columns",SCREEN_STATE.activeColumns.join(","));
  params.set("keyword",kw?kw.value.trim():"");
  if(ind&&ind.value)params.set("industries",ind.value);
  if(st&&st.checked)params.set("exclude_st","1");
  var a=document.createElement("a");
  a.href="/api/screen/export?"+params.toString();
  a.download="";
  document.body.appendChild(a);a.click();document.body.removeChild(a);
  showToast("已导出 "+d.results.length+" 条(按当前筛选)");
}

// ============ 回测页面 ============
async function loadBacktest(){
  var ct=document.getElementById("pageContent");
  ct.innerHTML=
    '<div class="panel" style="margin-bottom:1.5rem"><div class="panel-header"><span class="title">回测参数</span></div><div class="panel-body">'+
      '<div style="display:flex;gap:1rem;align-items:center;flex-wrap:wrap">'+
        '<label style="font-size:.7rem;color:var(--text-dim)">股票代码:</label>'+
        '<input id="btCode" value="600519" maxlength="6" style="width:90px;padding:.4rem;background:#0a0a15;border:1px solid var(--border);color:var(--text);border-radius:4px;font-size:.8rem;font-family:var(--font-mono)">'+
        '<label style="font-size:.7rem;color:var(--text-dim);margin-left:1rem">策略:</label>'+
        '<select id="btStrategy" style="padding:.4rem;background:#0a0a15;border:1px solid var(--border);color:var(--text);border-radius:4px;font-size:.8rem">'+
          '<option value="ma_cross">均线交叉</option><option value="momentum">动量策略</option><option value="value">价值因子</option></select>'+
        '<label style="font-size:.7rem;color:var(--text-dim);margin-left:1rem">回测天数:</label>'+
        '<select id="btDays" style="padding:.4rem;background:#0a0a15;border:1px solid var(--border);color:var(--text);border-radius:4px;font-size:.8rem">'+
          '<option value="252">1年</option><option value="504">2年</option><option value="756">3年</option><option value="1260" selected>5年</option></select>'+
        '<button class="btn btn-glow btn-sm" onclick="doBacktest()">&#9654; 开始回测</button>'+
      '</div></div></div><div id="btResults"></div>';
  setTimeout(doBacktest,300);
}

function btDate(d){var m=("0"+(d.getMonth()+1)).slice(-2),day=("0"+d.getDate()).slice(-2);return d.getFullYear()+"-"+m+"-"+day}

async function doBacktest(){
  var bx=document.getElementById("btResults");
  var code=(document.getElementById("btCode").value||"").trim();
  if(!/^\d{6}$/.test(code)){bx.innerHTML='<div class="panel" style="padding:2rem;text-align:center;color:var(--neon-pink)">请输入6位股票代码</div>';return}
  bx.innerHTML='<div class="loading">回测计算中...</div>';
  var days=Number(document.getElementById("btDays").value);
  var end=new Date(),start=new Date(end.getTime()-days*1.45*86400000);
  var body={strategy:document.getElementById("btStrategy").value,code:code,start_date:btDate(start),end_date:btDate(end)};
  var r=await api("/api/backtest",{method:"POST",body:JSON.stringify(body)});
  if(!r.success){bx.innerHTML='<div class="panel" style="padding:2rem;text-align:center;color:var(--neon-pink)">'+r.error+'</div>';return}
  var d=r.data,m=d.metrics||{};
  var num=function(v,suf){return v==null?"-":Number(v).toFixed(2)+suf};
  bx.innerHTML=
    '<div class="stat-row" style="grid-template-columns:repeat(5,1fr)">'+
      '<div class="stat-card"><div class="stat-label">累计收益</div><div class="stat-value '+chgClass(m.total_return)+'">'+(m.total_return==null?"-":chgSign(m.total_return)+"%")+'</div></div>'+
      '<div class="stat-card"><div class="stat-label">年化收益</div><div class="stat-value '+chgClass(m.annual_return)+'">'+(m.annual_return==null?"-":chgSign(m.annual_return)+"%")+'</div></div>'+
      '<div class="stat-card"><div class="stat-label">夏普比率</div><div class="stat-value cyan">'+num(m.sharpe_ratio,"")+'</div></div>'+
      '<div class="stat-card"><div class="stat-label">最大回撤</div><div class="stat-value pink">'+num(m.max_drawdown,"%")+'</div></div>'+
      '<div class="stat-card"><div class="stat-label">胜率</div><div class="stat-value amber">'+num(m.win_rate,"%")+'</div></div>'+
    '</div>'+
    '<div class="panel"><div class="panel-header"><span class="title">净值曲线</span><span class="info">'+code+' · 策略 vs 基准</span></div>'+
      '<div class="panel-body chart-box" id="btChart"></div></div>';
  var ec=(d.equity_curve||[]).filter(function(x){return x.value!=null});
  if(!ec.length){document.getElementById("btChart").innerHTML='<div class="loading">无净值数据</div>';return}
  var base=ec[0].value,bbase=ec[0].benchmark;
  var chart=ec.map(function(x){return {strategy:base?x.value/base*100:0,benchmark:(bbase&&x.benchmark!=null)?x.benchmark/bbase*100:null}});
  drawDualChart("btChart",chart);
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

// ============ 行业指数(申万一级 / 二级) ============
function setTopbarTitle(t){var el=document.querySelector(".topbar-title");if(el)el.textContent=t}
function syncSidebarActive(url){
  var links=document.querySelectorAll(".sidebar-nav a");
  links.forEach(function(a){
    if(a.getAttribute("href")===url)a.classList.add("active");
    else a.classList.remove("active");
  });
}

var indState={level:1,window:"3y",sort:"pe_pct",order:"desc",keyword:"",data:null,detail:null,valMetric:"pe"};

var IND_SORT_OPTS=[
  {k:"pe_pct",t:"PE 历史分位"},{k:"pb_pct",t:"PB 历史分位"},
  {k:"pe",t:"行业 PE"},{k:"pb",t:"行业 PB"},
  {k:"chg_1d",t:"日涨跌幅"},{k:"chg_5d",t:"近5日"},{k:"chg_20d",t:"近20日"},
  {k:"chg_ytd",t:"年初至今"},{k:"total_mv",t:"总市值"},{k:"turnover_rate",t:"换手率(估算)"},
  {k:"amount",t:"成交额"},{k:"amount_share",t:"成交额占比"},{k:"activity_ratio",t:"量能比"},
  {k:"up_ratio",t:"上涨家数占比"},{k:"dividend_yield",t:"股息率"}
];

function pctClass(p){if(p==null)return "pct-na";if(p<30)return "pct-low";if(p<70)return "pct-mid";return "pct-high"}
function pctColor(p){if(p==null)return "var(--text-dim)";if(p<30)return "var(--neon-green)";if(p<70)return "var(--neon-cyan)";return "var(--neon-pink)"}
function pctBar(p){
  if(p==null)return '<span class="pct-val pct-na">-</span>';
  return '<span class="pct-cell"><span class="pct-bar"><span class="pct-fill" style="width:'+Math.max(2,Math.min(100,p))+'%;background:'+pctColor(p)+';box-shadow:0 0 8px '+pctColor(p)+'"></span>'+
    '<span class="pct-marks"><i style="left:30%"></i><i style="left:70%"></i></span></span>'+
    '<span class="pct-val '+pctClass(p)+'">'+fmt(p,1)+'%</span></span>';
}
function pctText(p){return p==null?"-":fmt(p,1)+"%"}

async function loadIndustry(){
  var ct=document.getElementById("pageContent");
  setTopbarTitle("◆ INDUSTRY INDEX · 行业指数");
  syncSidebarActive("/industry");
  ct.innerHTML=
    '<div class="panel" style="margin-bottom:1.5rem"><div class="panel-header"><span class="title">行业指数控制台</span>'+
      '<span class="info" id="indInfo">加载中...</span></div><div class="panel-body">'+
      '<div style="display:flex;gap:1.2rem;align-items:flex-end;flex-wrap:wrap">'+
        '<div><div class="field-label">行业层级</div><div class="seg" id="indLevel">'+
          '<button data-lv="1" class="active">一级行业</button><button data-lv="2">二级行业(细分)</button></div></div>'+
        '<div><div class="field-label">估值分位窗口</div><div class="seg" id="indWindow">'+
          '<button data-w="1y">近1年</button><button data-w="3y" class="active">近3年</button>'+
          '<button data-w="5y">近5年</button><button data-w="all">全部</button></div></div>'+
        '<div style="flex:1;min-width:170px"><div class="field-label">搜索行业</div>'+
          '<input id="indKeyword" class="ctrl-input" placeholder="如 半导体 / 801080" onkeydown="if(event.key===\'Enter\')indSearch()"></div>'+
        '<div><div class="field-label">排序指标</div><select id="indSort" class="ctrl-input" onchange="indState.sort=this.value;loadIndustryList()">'+
          IND_SORT_OPTS.map(function(o){return '<option value="'+o.k+'">'+o.t+'</option>'}).join("")+'</select></div>'+
        '<div><div class="field-label">&nbsp;</div><button class="btn btn-outline btn-sm" onclick="indSortToggle()">⇅ 升降序</button></div>'+
        '<div><div class="field-label">&nbsp;</div><button class="btn btn-glow btn-sm" onclick="loadIndustryList()">⟳ 查询</button></div>'+
        '<div><div class="field-label">&nbsp;</div><button class="btn btn-outline btn-sm" onclick="syncIndustryData()">⇅ 同步行业数据</button></div>'+
      '</div>'+
      '<div class="legend" style="margin-top:.9rem">'+
        '<span><i style="background:var(--neon-green)"></i>低估 分位&lt;30%</span>'+
        '<span><i style="background:var(--neon-cyan)"></i>中性 30%~70%</span>'+
        '<span><i style="background:var(--neon-pink)"></i>高估 分位&gt;70%</span>'+
        '<span style="color:var(--text-dim)">PE/PB = 整体法(Σ总市值 / Σ(总市值/指标));分位窗口按当前成分股回溯</span>'+
        '<span id="indWindowNote" style="color:var(--neon-amber)"></span>'+
      '</div>'+
    '</div></div>'+
    '<div id="indKpi"></div>'+
    '<div class="panel"><div class="panel-header"><span class="title">行业估值与涨跌全景</span>'+
      '<span class="info">点击任意行查看行业详情与成分股</span></div>'+
      '<div class="table-wrap" id="indTable"><div class="loading">加载行业数据中...</div></div></div>';
  bindIndustryControls();
  loadIndustryList();
}

function bindIndustryControls(){
  var lv=document.getElementById("indLevel"),wn=document.getElementById("indWindow");
  if(lv)lv.querySelectorAll("button").forEach(function(b){
    b.addEventListener("click",function(){indState.level=Number(b.dataset.lv);
      lv.querySelectorAll("button").forEach(function(x){x.classList.remove("active")});
      b.classList.add("active");loadIndustryList()});
  });
  if(wn)wn.querySelectorAll("button").forEach(function(b){
    b.addEventListener("click",function(){indState.window=b.dataset.w;
      wn.querySelectorAll("button").forEach(function(x){x.classList.remove("active")});
      b.classList.add("active");loadIndustryList()});
  });
}
function indSortToggle(){indState.order=indState.order==="desc"?"asc":"desc";loadIndustryList()}
function indSearch(){indState.keyword=document.getElementById("indKeyword").value.trim();loadIndustryList()}

async function syncIndustryData(){
  if(!confirm("将联网同步申万行业清单/成分股/指数日线并重算行业估值(约 3~5 分钟),继续?"))return;
  showToast("行业数据同步已触发,完成后点击刷新");
  var r=await api("/api/sync/trigger",{method:"POST",body:JSON.stringify({type:"industry"})});
  if(!r.success)showToast("同步触发失败: "+r.error,true);
}

async function loadIndustryList(){
  var tb=document.getElementById("indTable");
  if(tb)tb.innerHTML='<div class="loading">加载行业数据中...</div>';
  var q="?level="+indState.level+"&window="+indState.window+"&sort="+indState.sort+"&order="+indState.order+
        (indState.keyword?"&keyword="+encodeURIComponent(indState.keyword):"");
  var r=await api("/api/industry/list"+q);
  var tb2=document.getElementById("indTable");
  if(!r.success){tb2.innerHTML='<div class="panel" style="padding:2rem;text-align:center;color:var(--neon-pink)">&#9888; '+r.error+'</div>';return}
  indState.data=r.data;
  renderIndustryKpi(r.data.meta);
  renderIndustryTable(r.data.industries);
}

function renderIndustryKpi(meta){
  var box=document.getElementById("indKpi");if(!box)return;
  var m=meta.market||{};
  var info=document.getElementById("indInfo");
  if(info)info.innerHTML="估值日 "+ (meta.valuation_date||"-") +" · 行情日 "+(meta.price_date||"-")+
    " · 窗口 "+(meta.window_label||meta.window)+" · "+meta.count+" 个行业 · 历史起点 "+(meta.data_start||"-");
  var ut=document.getElementById("updateTime");
  if(ut)ut.textContent=(meta.price_date||meta.valuation_date||"--:--:--");
  // 本地个股估值历史只有 2023-12 起,近5年/全部窗口实际可用长度就是现有数据
  var note=document.getElementById("indWindowNote");
  if(note){
    var w=meta.window;
    note.textContent=(w==="5y"||w==="all")
      ? "⚠ 本地估值历史自 "+ (meta.data_start||"2023-12-12") +" 起,该窗口实际按现有全部数据计算"
      : "";
  }
  box.innerHTML=
    '<div class="stat-row">'+
      '<div class="stat-card"><div class="stat-label">全市场 PE(TTM)</div><div class="stat-value amber">'+(m.pe==null?"-":fmt(m.pe,2))+'</div>'+
        '<div class="stat-change">历史分位 <span class="'+pctClass(m.pe_pct)+'">'+pctText(m.pe_pct)+'</span></div></div>'+
      '<div class="stat-card"><div class="stat-label">全市场 PB</div><div class="stat-value pink">'+(m.pb==null?"-":fmt(m.pb,2))+'</div>'+
        '<div class="stat-change">历史分位 <span class="'+pctClass(m.pb_pct)+'">'+pctText(m.pb_pct)+'</span></div></div>'+
      '<div class="stat-card"><div class="stat-label">全市场总市值</div><div class="stat-value cyan">'+(m.total_mv==null?"-":fmt(m.total_mv/1e12,2)+" 万亿")+'</div>'+
        '<div class="stat-change">A股 全市场</div></div>'+
      '<div class="stat-card"><div class="stat-label">估值两端(按 PE 分位)</div>'+
        '<div class="stat-value green" id="indCheap">-</div>'+
        '<div class="stat-change" id="indCheapSub">最便宜</div>'+
        '<div class="stat-value amber" id="indRich" style="font-size:1.05rem;margin-top:.35rem">-</div>'+
        '<div class="stat-change" id="indRichSub">最贵</div></div>'+
    '</div>';
}

function renderIndustryTable(list){
  var tb=document.getElementById("indTable");if(!tb)return;
  if(!list||!list.length){
    tb.innerHTML='<div class="empty-hint">暂无行业数据。点击右上角「同步行业数据」拉取申万行业清单与成分股。</div>';return;
  }
  var byPe=list.slice().sort(function(a,b){return (a.pe_pct==null?999:a.pe_pct)-(b.pe_pct==null?999:b.pe_pct)});
  var cheap=byPe[0],rich=byPe[byPe.length-1];
  var ce=document.getElementById("indCheap"),re=document.getElementById("indRich");
  if(ce&&cheap)ce.textContent=cheap.name;
  if(re&&rich)re.textContent=rich.name;
  var cs=document.getElementById("indCheapSub"),rs=document.getElementById("indRichSub");
  if(cs&&cheap)cs.innerHTML="PE 分位 "+pctText(cheap.pe_pct)+" · PE "+fmt(cheap.pe,1);
  if(rs&&rich)rs.innerHTML="PE 分位 "+pctText(rich.pe_pct)+" · PE "+fmt(rich.pe,1);

  function th(key,title,cls){
    var sorted=indState.sort===key;
    return '<th class="sortable '+(cls||"")+(sorted?" sorted":"")+'" onclick="indSortBy(\''+key+'\')">'+title+
      '<span class="arrow">'+(sorted?(indState.order==="desc"?"▼":"▲"):"⇅")+'</span></th>';
  }
  tb.innerHTML=
    '<table class="data-table sticky nowrap"><thead><tr>'+
      '<th>行业</th><th>成分</th>'+th("pe","PE(TTM)")+th("pe_pct","PE 分位")+th("pb","PB")+th("pb_pct","PB 分位")+
      th("turnover_rate","换手率≈")+th("activity_ratio","量能")+th("up_ratio","上涨占比")+
      th("amount","成交额")+th("amount_share","成交占比")+th("total_mv","总市值")+
      th("chg_1d","日涨跌")+th("chg_5d","5日")+th("chg_20d","20日")+th("chg_ytd","年初至今")+
    '</tr></thead><tbody>'+
    list.map(function(it){
      return '<tr class="clickable" onclick="openIndustryDetail(\''+it.code+'\')">'+
        '<td class="name ind-name">'+it.name+'<div style="font-size:.58rem;color:var(--text-dim);font-family:var(--font-mono)">'+it.code+
          (it.parent_name?' · '+it.parent_name:'')+(it.dividend_yield!=null?' · 股息率 '+fmt(it.dividend_yield,2)+'%':'')+'</div></td>'+
        '<td class="rank-num">'+(it.stock_count||"-")+'</td>'+
        '<td>'+(it.pe==null?"-":fmt(it.pe,1))+'</td>'+
        '<td>'+pctBar(it.pe_pct)+'</td>'+
        '<td>'+(it.pb==null?"-":fmt(it.pb,2))+'</td>'+
        '<td>'+pctBar(it.pb_pct)+'</td>'+
        '<td>'+(it.turnover_rate==null?"-":fmt(it.turnover_rate,2)+"%")+'</td>'+
        '<td>'+(it.activity_ratio==null?"-":fmt(it.activity_ratio,0)+"%")+'</td>'+
        '<td>'+(it.up_ratio==null?"-":fmt(it.up_ratio,1)+"%")+'</td>'+
        '<td>'+(it.amount==null?"-":fmtCap(it.amount/1e8))+'</td>'+
        '<td>'+(it.amount_share==null?"-":fmt(it.amount_share,2)+"%")+'</td>'+
        '<td>'+(it.total_mv==null?"-":fmtCap(it.total_mv/1e8))+'</td>'+
        '<td class="'+chgClass(it.chg_1d)+'">'+(it.chg_1d==null?"-":chgSign(it.chg_1d)+"%")+'</td>'+
        '<td class="'+chgClass(it.chg_5d)+'">'+(it.chg_5d==null?"-":chgSign(it.chg_5d)+"%")+'</td>'+
        '<td class="'+chgClass(it.chg_20d)+'">'+(it.chg_20d==null?"-":chgSign(it.chg_20d)+"%")+'</td>'+
        '<td class="'+chgClass(it.chg_ytd)+'">'+(it.chg_ytd==null?"-":chgSign(it.chg_ytd)+"%")+'</td>'+
      '</tr>';
    }).join("")+
    '</tbody></table>';
}

function indSortBy(key){
  if(indState.sort===key)indState.order=indState.order==="desc"?"asc":"desc";
  else{indState.sort=key;indState.order="desc"}
  var sel=document.getElementById("indSort");if(sel)sel.value=indState.sort;
  loadIndustryList();
}

// ---- 行业详情抽屉 ----
async function openIndustryDetail(code){
  var dr=document.getElementById("industryDrawer");
  if(!dr){
    dr=document.createElement("div");dr.id="industryDrawer";dr.className="drawer";
    document.body.appendChild(dr);
  }
  dr.classList.add("show");
  dr.innerHTML='<div class="drawer-head"><div class="drawer-title">载入中...</div>'+
    '<button class="btn btn-outline btn-sm" onclick="closeIndustryDetail()">✕ 关闭</button></div>'+
    '<div class="drawer-body"><div class="loading">加载行业详情...</div></div>';
  var r=await api("/api/industry/detail?code="+encodeURIComponent(code)+"&window="+indState.window);
  var body=dr.querySelector(".drawer-body"),title=dr.querySelector(".drawer-title");
  if(!r.success){
    body.innerHTML='<div class="panel" style="padding:2rem;color:var(--neon-pink)">'+r.error+'</div>';return;
  }
  indState.detail=r.data;
  var d=r.data,info=d.info,m=d.metrics||{},idx=d.index||{};
  title.innerHTML=d.info.name+'<span class="mini-tag">'+(d.info.level===1?"申万一级":"申万二级")+'</span>'+
    (d.info.parent_name?'<span class="mini-tag">'+d.info.parent_name+'</span>':'')+
    '<span class="mini-tag">'+d.info.code+'</span>';
  function mv(k,label,suf,cls){
    return '<div class="metric-box"><div class="k">'+label+'</div><div class="v '+(cls||"")+'">'+
      (k==null?"-":(typeof k==="number"?fmt(k,2):k)+(suf||""))+'</div></div>';
  }
  function mv1(k,label,suf,cls){
    return '<div class="metric-box"><div class="k">'+label+'</div><div class="v '+(cls||"")+'">'+
      (k==null?"-":(typeof k==="number"?fmt(k,1):k)+(suf||""))+'</div></div>';
  }
  var chgBox=function(label,val){
    return '<div class="metric-box"><div class="k">'+label+'</div><div class="v '+chgClass(val)+'">'+
      (val==null?"-":chgSign(val)+"%")+'</div></div>';
  };
  body.innerHTML=
    '<div class="metric-grid">'+
      mv(m.pe,"行业 PE(整体法)","")+mv(m.pe_avg,"PE 等权平均","")+
      '<div class="metric-box"><div class="k">PE 历史分位</div><div class="v '+pctClass(m.pe_pct)+'">'+pctText(m.pe_pct)+'</div></div>'+
      mv(m.pb,"行业 PB","")+
      '<div class="metric-box"><div class="k">PB 历史分位</div><div class="v '+pctClass(m.pb_pct)+'">'+pctText(m.pb_pct)+'</div></div>'+
      mv(m.turnover_rate,"换手率≈(成交额/总市值)","%")+
      mv1(m.amount==null?null:(m.amount/1e8),"当日成交额"," 亿")+
      mv(m.amount_share,"成交额占全市场","%")+
      mv(m.activity_ratio,"量能比(20日)","%")+
      '<div class="metric-box"><div class="k">总市值</div><div class="v">'+
        (m.total_mv==null?"-":fmtCap(m.total_mv/1e8))+'</div></div>'+
      mv(m.up_ratio,"上涨家数占比","%")+
      chgBox("指数日涨跌",idx.chg_1d)+chgBox("近5日",idx.chg_5d)+chgBox("近20日",idx.chg_20d)+
      chgBox("近60日",idx.chg_60d)+chgBox("年初至今",idx.chg_ytd)+
      (info.dividend_yield!=null?mv(info.dividend_yield,"静态股息率","%"):"")+
    '</div>'+
    '<div class="panel" style="margin-bottom:1.2rem"><div class="panel-header"><span class="title">行业指数走势</span>'+
      '<span class="info">近 260 个交易日 · 最新 '+(idx.close==null?"-":fmt(idx.close,2))+'</span></div>'+
      '<div class="chart-box-2" id="indIndexChart"></div></div>'+
    '<div class="panel" style="margin-bottom:1.2rem"><div class="panel-header"><span class="title">估值历史与分位带</span>'+
      '<span style="display:flex;align-items:center;gap:.8rem"><span class="info" id="indValInfo"></span>'+
      '<span class="seg" id="indValSeg"><button data-m="pe" class="active">PE</button><button data-m="pb">PB</button></span>'+
      '</span></div>'+
      '<div class="chart-box-2" id="indValChart"></div>'+
      '<div class="legend" style="padding:0 1rem .8rem">'+
        '<span><i style="background:#00e5ff"></i>PE 序列</span>'+
        '<span><i style="background:#b347ea"></i>PB 序列</span>'+
        '<span><i style="background:rgba(255,255,255,.35)"></i>25/50/75 分位带</span>'+
      '</div></div>'+
    '<div class="panel"><div class="panel-header"><span class="title">成分股</span>'+
      '<span class="info">'+((d.stocks||[]).length)+' 只 · 含个股自身历史估值分位</span></div>'+
      '<div class="scroll-x"><div class="table-wrap" style="max-height:420px" id="indStocks"></div></div></div>';
  drawSingleLineChart(document.getElementById("indIndexChart"),{chart_data:d.index_series||[]},{color:"#00e5ff",showChange:false});
  indState.valMetric="pe";
  drawIndustryValChart(document.getElementById("indValChart"),d.series||[],d.bands||{},"pe");
  switchValMetric("pe");
  var seg=document.getElementById("indValSeg");
  if(seg)seg.querySelectorAll("button").forEach(function(b){
    b.addEventListener("click",function(){switchValMetric(b.dataset.m)});
  });
  renderIndustryStocks(d.stocks||[]);
}

function closeIndustryDetail(){
  var dr=document.getElementById("industryDrawer");
  if(dr)dr.classList.remove("show");
}

// ---- 估值分位图(单指标 + 分位带) ----
function drawIndustryValChart(box,series,bands,metric){
  if(!box)return;
  if(!series.length){box.innerHTML='<div class="empty-hint">暂无估值序列</div>';return}
  var key=metric||"pe";
  var vals=series.map(function(s){return s[key]}).filter(function(v){return v!=null});
  if(!vals.length){box.innerHTML='<div class="empty-hint">该指标暂无序列</div>';return}
  var min=Math.min.apply(null,vals),max=Math.max.apply(null,vals),range=max-min||1;
  var w=760,h=250,pl=52,pr=16,pt=14,pb2=26,cw=w-pl-pr,ch=h-pt-pb2;
  function xs(i){return pl+(i/((series.length-1)||1))*cw}
  function ys(v){return pt+ch-((v-min)/range)*ch}
  function pts(k){
    var seg=[],started=false;
    series.forEach(function(s,i){
      var v=s[k];
      if(v==null){started=false;return}
      seg.push((started?"L":"M")+xs(i).toFixed(1)+","+ys(v).toFixed(1));
      started=true;
    });
    return seg.join(" ");
  }
  var grid="";
  for(var g=0;g<=4;g++){
    var val=min+range*g/4, y=ys(val);
    grid+='<line x1="'+pl+'" y1="'+y.toFixed(1)+'" x2="'+(w-pr)+'" y2="'+y.toFixed(1)+'" stroke="rgba(255,255,255,.05)"/>'+
      '<text x="'+(pl-6)+'" y="'+(y+3).toFixed(1)+'" fill="#666" font-size="9" text-anchor="end">'+fmt(val,1)+'</text>';
  }
  var bandHtml="",curLine="",color=key==="pb"?"#b347ea":"#00e5ff";
  var b=bands[key];
  if(b){
    bandHtml+='<line x1="'+pl+'" y1="'+ys(b.p25).toFixed(1)+'" x2="'+(w-pr)+'" y2="'+ys(b.p25).toFixed(1)+'" stroke="rgba(255,255,255,.18)" stroke-dasharray="4,3"/>'+
      '<line x1="'+pl+'" y1="'+ys(b.median).toFixed(1)+'" x2="'+(w-pr)+'" y2="'+ys(b.median).toFixed(1)+'" stroke="rgba(255,255,255,.3)" stroke-dasharray="6,3"/>'+
      '<line x1="'+pl+'" y1="'+ys(b.p75).toFixed(1)+'" x2="'+(w-pr)+'" y2="'+ys(b.p75).toFixed(1)+'" stroke="rgba(255,255,255,.18)" stroke-dasharray="4,3"/>';
  }
  var cur=series[series.length-1];
  if(cur&&cur[key]!=null){
    var y=ys(cur[key]);
    curLine='<circle cx="'+xs(series.length-1).toFixed(1)+'" cy="'+y.toFixed(1)+'" r="4" fill="#ffb000"/>'+
      '<text x="'+(xs(series.length-1)-8).toFixed(1)+'" y="'+(y-8).toFixed(1)+'" fill="#ffb000" font-size="10" text-anchor="end">当前 '+fmt(cur[key],1)+'</text>';
  }
  box.innerHTML='<svg viewBox="0 0 '+w+' '+h+'" style="width:100%;height:250px">'+
    grid+bandHtml+
    '<path d="'+pts(key)+'" fill="none" stroke="'+color+'" stroke-width="1.8" stroke-linejoin="round"/>'+
    curLine+
    '<text x="'+pl+'" y="'+(h-8)+'" fill="#666" font-size="9">'+series[0].date+'</text>'+
    '<text x="'+(w-pr)+'" y="'+(h-8)+'" fill="#666" font-size="9" text-anchor="end">'+series[series.length-1].date+'</text>'+
    '</svg>';
}

function switchValMetric(metric){
  var d=indState.detail;if(!d)return;
  indState.valMetric=metric;
  drawIndustryValChart(document.getElementById("indValChart"),d.series||[],d.bands||{},metric);
  var btns=document.querySelectorAll("#indValSeg button");
  for(var i=0;i<btns.length;i++)btns[i].classList.toggle("active",btns[i].dataset.m===metric);
  var info=document.getElementById("indValInfo");
  var b=(d.bands||{})[metric];
  if(info&&b)info.innerHTML=(metric==="pb"?"PB":"PE")+" · 当前 "+fmt(b.current,2)+
    " · 25/50/75 分位 "+fmt(b.p25,1)+" / "+fmt(b.median,1)+" / "+fmt(b.p75,1)+
    " · 区间 "+fmt(b.min,1)+"~"+fmt(b.max,1);
}

function renderIndustryStocks(list){
  var box=document.getElementById("indStocks");if(!box)return;
  if(!list.length){box.innerHTML='<div class="empty-hint">暂无成分股</div>';return}
  box.innerHTML='<table class="tbl-sm"><thead><tr>'+
    '<th>代码</th><th>名称</th><th>现价</th><th>涨跌</th><th>PE</th><th>PE分位</th><th>PB</th><th>PB分位</th><th>换手≈%</th><th>成交额(亿)</th><th>市值(亿)</th><th>权重%</th>'+
    '</tr></thead><tbody>'+
    list.map(function(s){
      return '<tr><td style="color:var(--neon-cyan);font-family:var(--font-mono)">'+s.code+'</td>'+
        '<td>'+s.name+'</td>'+
        '<td>'+(s.price==null?"-":fmt(s.price,2))+'</td>'+
        '<td class="'+chgClass(s.change_pct)+'">'+(s.change_pct==null?"-":chgSign(s.change_pct)+"%")+'</td>'+
        '<td>'+(s.pe==null?"-":fmt(s.pe,1))+'</td>'+
        '<td>'+pctBar(s.pe_pct)+'</td>'+
        '<td>'+(s.pb==null?"-":fmt(s.pb,2))+'</td>'+
        '<td>'+pctBar(s.pb_pct)+'</td>'+
        '<td>'+(s.turnover_rate==null?"-":fmt(s.turnover_rate,2))+'</td>'+
        '<td>'+(s.amount==null?"-":fmt(s.amount/1e8,2))+'</td>'+
        '<td>'+(s.total_mv==null?"-":fmt(s.total_mv/1e8,1))+'</td>'+
        '<td>'+(s.weight==null?"-":fmt(s.weight,2))+'</td></tr>';
    }).join("")+'</tbody></table>';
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
  var hasBench=data.some(function(d){return d.benchmark!=null});
  var sv=data.map(function(d){return d.strategy});
  var bv=hasBench?data.map(function(d){return d.benchmark}).filter(function(v){return v!=null}):[];
  var all=sv.concat(bv);var min=Math.min.apply(null,all),max=Math.max.apply(null,all),range=max-min||1;
  var w=600,h=320,pl=50,pr=20,pt=20,pb=40,cw=w-pl-pr,ch=h-pt-pb;
  function xs(i){return pl+(i/((data.length-1)||1))*cw}
  function ys(v){return pt+ch-((v-min)/range)*ch}
  var sPts=data.map(function(d,i){return xs(i)+","+ys(d.strategy)}).join(" ");
  var bPts=hasBench?data.map(function(d,i){return d.benchmark!=null?xs(i)+","+ys(d.benchmark):null}).filter(Boolean).join(" "):"";
  var area=xs(0)+","+(h-pb)+" "+data.map(function(d,i){return xs(i)+","+ys(d.strategy)}).join(" ")+" "+xs(data.length-1)+","+(h-pb);
  bx.innerHTML=
    '<div class="chart-legend"><span><span class="dot" style="background:var(--neon-cyan)"></span>策略</span>'+(hasBench?'<span><span class="dot" style="background:var(--neon-amber)"></span>基准</span>':'')+'</div>'+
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

// ============ 数据更新(手动同步 → 写库) ============
var syncState={tasks:[],tables:{},deltas:{},taskId:null,type:null,poll:null,logs:null,logHint:"-"};

function openDataSyncModal(){
  var mb=document.getElementById("modalBox");
  var ov=document.getElementById("modalOverlay");
  mb.className="modal modal-wide";
  ov.classList.add("modal-overlay-wide");
  mb.innerHTML='<h3>⇅ 数据更新 · 手动同步并写入数据库</h3>'+
    '<div id="syncBody"><div class="loading">加载同步任务...</div></div>'+
    '<div class="btn-row">'+
      '<button class="btn btn-outline btn-sm" onclick="loadSyncTasks()">⟳ 刷新状态</button>'+
      '<button class="btn btn-glow btn-sm" onclick="closeModal()">关闭</button></div>';
  ov.classList.add("show");
  loadSyncTasks();
}

async function loadSyncTasks(){
  var body=document.getElementById("syncBody");
  if(body)body.innerHTML='<div class="loading">加载同步任务...</div>';
  var r=await api("/api/sync/tasks");
  var b=document.getElementById("syncBody");
  if(!r.success){if(b)b.innerHTML='<div class="panel" style="padding:1.5rem;color:var(--neon-pink)">'+r.error+'</div>';return}
  syncState.tasks=r.data.tasks||[];
  syncState.tables=r.data.tables||{};
  if(b)b.innerHTML=renderSyncPanel();
  bindSyncButtons();
}

function syncLastText(last){
  if(!last)return '<span class="t-last">从未同步</span>';
  var cls=last.status==="success"?"ok":(last.status==="failed"?"bad":"run");
  var t=(last.started_at||"").replace("T"," ").slice(0,19);
  return '<span class="t-last"><span class="'+cls+'">'+(last.status||"?")+'</span> · '+t+
    (last.rows_affected?' · 写入 '+Number(last.rows_affected).toLocaleString()+' 行':'')+
    (last.message?' · '+String(last.message).slice(0,80):'')+'</span>';
}

function renderSyncPanel(){
  var h='<div class="sync-panel-h"><span>同步任务</span><span style="color:var(--text-dim)">点击「同步」在后台写库,完成后下方显示各表行数变化</span></div>';
  h+='<div class="sync-grid">';
  syncState.tasks.forEach(function(t){
    var run=syncState.taskId&&syncState.type===t.type;
    h+='<div class="sync-task'+(run?" running":"")+'" id="syncTask_'+t.type+'">'+
      '<div>'+
        '<div class="t-name">'+t.name+'<span class="cost">'+t.cost+'</span></div>'+
        '<div class="t-desc">'+t.desc+'</div>'+
        syncLastText(t.last)+
        (t.args&&t.args.length?'<div class="t-args">'+t.args.map(function(a){
            return '<input id="syncArg_'+t.type+'_'+a.flag.replace(/-/g,"")+'" placeholder="'+(a.placeholder||a.flag)+'">'+
                   '<span class="hint">'+a.flag+'</span>';
          }).join("")+'</div>':'')+
      '</div>'+
      '<div style="text-align:right">'+
        '<button class="btn '+(run?"btn-outline":"btn-glow")+' btn-sm" '+(run?"disabled":"")+
        ' onclick="startSync(\''+t.type+'\')">'+(run?'<span class="spin"></span>运行中':'▶ 同步')+'</button>'+
      '</div>'+
    '</div>';
  });
  h+='</div>';
  h+='<div class="sync-panel-h"><span>数据库表行数</span><span style="color:var(--text-dim)" id="syncDeltaHint">'+syncDeltaHintText()+'</span></div>';
  h+='<div class="sync-tables">'+renderSyncTables()+'</div>';
  h+='<div class="sync-panel-h"><span>运行日志</span><span style="color:var(--text-dim)" id="syncLogHint">'+(syncState.logHint||"-")+'</span></div>';
  h+='<div class="sync-log" id="syncLog">'+(syncState.logs&&syncState.logs.length?renderSyncLog(syncState.logs):'尚未运行同步任务')+'</div>';
  return h;
}

// 日志行着色
function renderSyncLog(lines){
  return lines.map(function(line){
    var cls="";
    if(/failed|ERROR|Traceback/i.test(line))cls="err";
    else if(/done|success|written|ALL DONE/i.test(line))cls="ok";
    else if(/start|progress/i.test(line))cls="hl";
    return '<span class="'+cls+'">'+String(line).replace(/&/g,"&amp;").replace(/</g,"&lt;")+'</span>';
  }).join("\n");
}

// 表行数增量提示文案
function syncDeltaHintText(){
  var ks=Object.keys(syncState.deltas||{});
  if(!ks.length)return "当前 db/quant.db";
  return "本次写入: "+ks.map(function(k){return k+" "+(syncState.deltas[k]>0?"+":"")+Number(syncState.deltas[k]).toLocaleString()+" 行";}).join("、");
}

function renderSyncTables(){
  var h='';
  Object.keys(syncState.tables).sort(function(a,b){return syncState.tables[b]-syncState.tables[a]}).forEach(function(k){
    var d=syncState.deltas[k];
    h+='<div class="sync-tb"><div class="n">'+k+'</div><div class="v">'+Number(syncState.tables[k]).toLocaleString()+'</div>'+
      (d?'<div class="d '+(d>0?"up":"down")+'">'+(d>0?"+":"")+Number(d).toLocaleString()+' 行</div>':'<div class="d" style="color:var(--text-dim)">-</div>')+
      '</div>';
  });
  return h;
}

function bindSyncButtons(){
  // 参数输入回车即执行
  document.querySelectorAll(".sync-task input").forEach(function(inp){
    inp.addEventListener("keydown",function(e){if(e.key==="Enter")startSync(inp.id.split("_")[1])});
  });
}

async function startSync(type){
  if(syncState.taskId){showToast("已有任务在运行,请等它结束",true);return}
  var args={};
  document.querySelectorAll("#syncTask_"+type+" input").forEach(function(inp){
    var flag=inp.id.replace("syncArg_"+type+"_","--").replace(/([a-z])([A-Z])/g,"$1-$2").toLowerCase();
    if(inp.value.trim())args[flag]=inp.value.trim();
  });
  var row=document.getElementById("syncTask_"+type);
  if(row){row.classList.add("running");row.querySelector("button").innerHTML='<span class="spin"></span>运行中';}
  var r=await api("/api/sync/trigger",{method:"POST",body:JSON.stringify({type:type,args:args})});
  if(!r.success){
    if(row){row.classList.remove("running");row.querySelector("button").innerHTML='▶ 同步';}
    showToast("触发失败: "+r.error,true);return;
  }
  syncState.taskId=r.data.task_id;syncState.type=type;
  showToast("已触发 "+type+" 同步,后台写库中");
  syncState.logs=null;syncState.logHint="启动中 · "+type;
  var lg=document.getElementById("syncLog");if(lg){lg.innerHTML="等待子进程启动...";lg.scrollTop=lg.scrollHeight;}
  var lh=document.getElementById("syncLogHint");if(lh)lh.textContent=syncState.logHint;
  pollSyncStatus();
}

async function pollSyncStatus(){
  if(!syncState.taskId)return;
  var r=await api("/api/sync/status/"+syncState.taskId);
  if(r.success){
    var d=r.data;
    var lg=document.getElementById("syncLog");
    if(d.log_tail&&d.log_tail.length){
      syncState.logs=d.log_tail;
      syncState.logHint=d.alive?("运行中 · "+d.task.sync_type):("已结束 · "+d.task.sync_type);
    }
    if(lg&&syncState.logs&&syncState.logs.length){
      lg.innerHTML=renderSyncLog(syncState.logs);
      lg.scrollTop=lg.scrollHeight;
    }
    var hint=document.getElementById("syncLogHint");
    if(hint&&syncState.logHint)hint.textContent=syncState.logHint;
    if(d.tables_now){syncState.tables=d.tables_now;}
    if(d.tables_delta){syncState.deltas=d.tables_delta;}
    var dh=document.getElementById("syncDeltaHint");
    if(dh)dh.textContent=syncDeltaHintText();
    // 表格行数刷新
    var grid=document.querySelector(".sync-tables");
    if(grid)grid.innerHTML=renderSyncTables();
    if(!d.alive){
      var t=document.getElementById("syncTask_"+syncState.type);
      if(t){t.classList.remove("running");var b=t.querySelector("button");if(b)b.innerHTML='▶ 同步';}
      syncState.taskId=null;syncState.type=null;
      showToast("同步任务已结束");
      loadSyncTasks();
      return;
    }
  }
  syncState.poll=setTimeout(pollSyncStatus,2000);
}

// ============ 刷新 ============
function refreshAll(){
  var p=window.location.pathname;
  if(p==="/"||p==="")loadDashboard();   // loadDashboard 内部已调用情绪/两融/宽度面板
  else if(p==="/screen")doScreen();
  else if(p==="/backtest")doBacktest();
  else if(p==="/portfolio")doPortfolioOpt();
  else if(p==="/risk")doRiskCalc();
  else if(p==="/industry")loadIndustryList();
}

// ============ 路由初始化 ============
(function route(){
  var p=window.location.pathname;
  if(typeof syncSidebarActive==="function")syncSidebarActive(p);
  if(p==="/"||p==="")loadDashboard();
  else if(p==="/screen")loadScreen();
  else if(p==="/backtest")loadBacktest();
  else if(p==="/portfolio")loadPortfolio();
  else if(p==="/risk")loadRisk();
  else if(p==="/industry")loadIndustry();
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
    else if(url==="/industry")loadIndustry();
  });
});
