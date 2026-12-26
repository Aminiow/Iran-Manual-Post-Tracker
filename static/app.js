
const $=s=>document.querySelector(s),$$=s=>[...document.querySelectorAll(s)];
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';');
const R=document.documentElement,K='post-tracker-theme';
$('#theme').onclick=()=>{const d=R.dataset.theme=='dark'||(R.dataset.theme=='auto'&&matchMedia('(prefers-color-scheme:dark)').matches);R.dataset.theme=localStorage[K]=d?'light':'dark'};
addEventListener('click',e=>{const d=$('.um');d&&!d.contains(e.target)&&d.classList.remove('open')});
function toast(m,k=''){const t=document.createElement('div');t.className='toast '+k;t.textContent=m;$('#toasts').append(t);setTimeout(()=>t.style.opacity=0,3800);setTimeout(()=>t.remove(),4200)}
async function api(u,o={}){const r=await fetch(u,{credentials:'same-origin',...o});let j={};try{j=await r.json()}catch{}if(!r.ok)throw Error(j.error||'HTTP '+r.status);return j}
const post=(u,b)=>api(u,b?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)}:{method:'POST'});
const ORD=['loading','captcha','waiting_captcha','submit','loaded','end'],T={};
function stepper(id,st){const el=$('#sp'+id);if(!el)return;el.hidden=0;const i=ORD.indexOf(st);el.querySelectorAll('i').forEach(d=>{const k=ORD.indexOf(d.dataset.s);d.classList.toggle('done',k<i||(k==i&&st=='end'));d.classList.toggle('on',k==i&&st!='end')})}
function hideCap(id){const c=$('#cap'+id);if(c)c.hidden=1;clearInterval(T[id]);delete T[id]}
function showCap(id,orig,exp){const c=$('#cap'+id);if(!c)return;const im=$('#img'+id);if(!im)return;
const src='/captchas/'+encodeURIComponent(orig)+'?t='+Date.now();
if(im.dataset.orig!==orig){im.dataset.orig=orig;im.src=src;const ci=$('#code'+id);if(ci)ci.value=''}
c.hidden=0;
if(!T[id]&&exp){const end=+new Date(exp);const tm=$('#tm'+id);const tick=()=>{const l=Math.max(0,(end-Date.now())/1000|0);if(tm)tm.textContent=l?l+' ثانیه':'منقضی';if(!l)hideCap(id)};T[id]=setInterval(tick,500);tick()}}
async function sendCode(id,b){const v=($('#code'+id)?.value||'').trim();if(!/^\d{4}$/.test(v))return toast('کد باید چهار رقم باشد','err');b.disabled=1;
try{await post(`/api/parcels/${id}/captcha`,{code:v});hideCap(id);toast('کد ارسال شد','ok')}
catch(e){toast(e.message||'کد نامعتبر است','err');wrongCountdown(id);}
finally{b.disabled=0}}

/* Red bar drains over 3s, input cleared, then the image swaps to the new
   server-issued captcha if one was passed. Called on captcha_wrong or POST error. */
function wrongCountdown(id, newOrig, expires){
  const bar=$('#bar'+id), wrap=$('#cap'+id), inp=$('#code'+id), tm=$('#tm'+id);
  if(!wrap) return;
  wrap.hidden=0;
  if(bar){bar.hidden=0; const fill=bar.querySelector('i'); if(fill){fill.style.transition='none'; fill.style.width='100%'; void fill.offsetWidth; fill.style.transition='width 3s linear'; fill.style.width='0%';} }
  if(inp){inp.disabled=true; inp.value='';}
  toast('کد امنیتی نامعتبر است — کد جدید در حال آماده‌سازی…','err');
  let left=3;
  if(tm) tm.textContent=left+' ثانیه';
  const iv=setInterval(()=>{
    left--; if(tm) tm.textContent=left?left+' ثانیه':'آماده';
    if(left<=0){
      clearInterval(iv);
      if(bar) bar.hidden=1;
      if(inp){inp.disabled=false; inp.value=''; try{inp.focus()}catch{}}
      if(newOrig){const im=$('#img'+id); if(im){im.dataset.orig=newOrig; im.src='/captchas/'+encodeURIComponent(newOrig)+'?t='+Date.now();}}
      if(tm && expires) { /* poll() will reset the countdown via showCap */ }
      toast('کد پاک شد — کد جدید آماده است','ok');
    }
  },1000);
}
const busy=b=>{if(!b)return;b.disabled=1;b.innerHTML='<span class="spin"></span> در حال اجرا'};
const idle=(b,txt)=>{if(!b)return;b.disabled=0;b.textContent=txt};

/* ── hourly schedule banner (home + each parcel page) ── */
let _schNextEnd=0, _schLastEnd=null, _schCount=0, _schEnabled=false;
function _fmtDur(sec){
  sec=Math.max(0,Math.floor(sec));
  const h=Math.floor(sec/3600), m=Math.floor((sec%3600)/60), s=sec%60;
  if(h>0) return h+' ساعت و '+m+' دقیقه';
  if(m>0) return m+' دقیقه';
  return s+' ثانیه';
}
function _paintSch(){
  const bar=document.getElementById('schBar'), t=document.getElementById('schText');
  if(!bar||!t) return;
  if(!_schEnabled){ bar.hidden=true; return; }
  bar.hidden=false;
  const now=Date.now();
  const nextSec=_schNextEnd?Math.max(0,Math.floor((_schNextEnd-now)/1000)):null;
  const lastSec=_schLastEnd!=null?Math.max(0,Math.floor((now-_schLastEnd)/1000)):null;
  let parts=[];
  if(nextSec!=null) parts.push('بعدی: '+_fmtDur(nextSec)+' دیگر');
  if(lastSec!=null) parts.push('آخرین: '+_fmtDur(lastSec)+' پیش ('+_schCount+' مرسوله)');
  t.textContent=parts.join(' · ')||'—';
}
async function _refreshSch(){
  try{
    const s=await api('/api/schedule');
    _schEnabled=!!s.enabled;
    _schCount=s.last_count||0;
    _schNextEnd=(_schEnabled&&s.seconds_to_next!=null)?(Date.now()+s.seconds_to_next*1000):0;
    _schLastEnd=(s.seconds_since_last!=null)?(Date.now()-s.seconds_since_last*1000):null;
    _paintSch();
  }catch(e){}
}
if(document.getElementById('schBar')){
  _refreshSch();
  setInterval(_refreshSch,30000);
  setInterval(_paintSch,1000);
}

/* ── browser notifications (standby via service worker) ── */
const NOTIF_ICON="data:image/svg+xml;utf8," + encodeURIComponent(
  "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'><rect width='64' height='64' rx='12' fill='%2308317d'/><text x='50%25' y='55%25' text-anchor='middle' font-size='36'>📮</text></svg>");
const NOTIF={
  reg:null, swReady:false, pollTimer:null, lastPerm:null, _tagSeq:0,
  async init(){
    if(!('serviceWorker' in navigator)||!('Notification' in window)) return;
    try{ await navigator.serviceWorker.register('/sw.js'); }
    catch(e){ console.warn('sw register failed', e); }
    try{
      this.reg = await navigator.serviceWorker.ready;
      this.swReady = true;
    }catch(e){ console.warn('sw ready failed', e); }
    const b=document.getElementById('notifBtn'), t=document.getElementById('notifTest');
    if(b) b.addEventListener('click',()=>this.onBtnClick());
    if(t) t.addEventListener('click',()=>this.test());
    this.lastPerm = Notification.permission;
    this.paint();
    addEventListener('visibilitychange', ()=>this.refresh());
    addEventListener('focus', ()=>this.refresh());
    this.pollTimer = setInterval(()=>this.refresh(), 30000);
    this.refresh();
  },
  refresh(){
    const p = Notification.permission;
    if(p !== this.lastPerm){ this.lastPerm = p; this.paint(); }
    if(p === 'granted') this.poll();
  },
  paint(){
    const b=document.getElementById('notifBtn'), t=document.getElementById('notifTest');
    if(!b||!t||!('Notification' in window)) return;
    const p=Notification.permission;
    b.hidden=false; t.hidden=true;
    if(p==='granted'){
      b.textContent='🔕 غیرفعال‌سازی اعلان'; b.disabled=false;
      b.title='برای قطع کامل، از تنظیمات مرورگر مجوز این سایت را لغو کنید';
      t.hidden=false; t.disabled=false;
    } else if(p==='denied'){
      b.textContent='🔕 اعلان‌ها مسدود'; b.disabled=false;
      b.title='مجوز را از تنظیمات مرورگر برای این سایت فعال کنید';
    } else {
      b.textContent='🔔 فعال‌سازی اعلان'; b.disabled=false;
      b.title='دریافت اعلان مرورگر برای رویدادهای جدید';
    }
  },
  async onBtnClick(){
    const p=Notification.permission;
    if(p==='granted'){
      toast('برای غیرفعال‌سازی کامل، مجوز اعلان این سایت را از تنظیمات مرورگر لغو کنید','ok');
      return;
    }
    if(p==='denied'){
      toast('مجوز اعلان مسدود است — از تنظیمات مرورگر برای این سایت فعال کنید','err');
      return;
    }
    await this._askPermissionAndWizard();
  },
  async _askPermissionAndWizard(){
    toast('برای دریافت اعلان، به مرورگر اجازه بدهید…','ok');
    let p2;
    try{ p2 = await Notification.requestPermission(); }
    catch(e){ return toast('خطا در فعال‌سازی اعلان: '+e.message,'err'); }
    this.lastPerm = p2; this.paint();
    if(p2 !== 'granted'){
      if(p2 === 'denied') toast('مجوز مسدود شد — از تنظیمات مرورگر اجازه دهید','err');
      else toast('بدون اجازه، اعلان ممکن نیست','err');
      return;
    }
    await this._testWizard();
  },
  async _testWizard(){
    const want = await this._ask('اعلان‌ها فعال شد ✅',
      'آیا می‌خواهید یک اعلان آزمایشی بفرستیم؟',
      ['بله، بفرست', 'خیر']);
    if(want !== 0){
      toast('روز خوبی داشته باشید 🌤','ok');
      return;
    }
    const ok = await this.show('اعلان آزمایشی',
      'اعلان‌ها کار می‌کنند ✅ — این پیام را دیدید؟', {url:'/'});
    if(!ok){
      return toast('ارسال اعلان ناموفق بود — کنسول مرورگر را ببینید','err');
    }
    const saw = await this._ask('اعلان آزمایشی فرستادیم',
      'آیا اعلان را دیدید / دریافت کردید؟',
      ['بله، دیدم', 'خیر، ندیدم']);
    if(saw === 0){
      return toast('عالی! اعلان‌ها فعال است ✅','ok');
    }
    try{ localStorage['post-tracker-notif-disabled']='1'; }catch{}
    toast('اعلان‌ها غیرفعال شد — اگر خواستید دوباره از دکمه 🔔 فعال کنید','ok');
    this.paint();
  },
  _nextTag(prefix){
    this._tagSeq = (this._tagSeq||0) + 1;
    return (prefix||'notif') + '-' + Date.now() + '-' + this._tagSeq;
  },
  async show(title, body, data){
    if(Notification.permission!=='granted') return false;
    if(!this.swReady){
      try{ this.reg = await navigator.serviceWorker.ready; this.swReady = true; }
      catch(e){ console.warn('sw still not ready', e); }
    }
    // Chrome requires a non-empty `tag` when `renotify: true`.
    // Always give a tag; use a unique one for tests so they pop every time.
    const tag = (data && data.tag) ? String(data.tag) : this._nextTag('notif');
    if(this.reg && this.reg.showNotification){
      try{
        await this.reg.showNotification(title,{
          body: body||'',
          icon: NOTIF_ICON,
          tag: tag,
          data: Object.assign({ url:'/' }, data||{}),
          renotify: true,
        });
        return true;
      }catch(e){
        console.warn('sw showNotification failed', e);
        // Retry without renotify as last resort (some builds reject the flag).
        try{
          await this.reg.showNotification(title,{
            body: body||'', icon: NOTIF_ICON, tag: tag,
            data: Object.assign({ url:'/' }, data||{}),
          });
          return true;
        }catch(e2){ console.warn('sw showNotification retry failed', e2); }
      }
    }
    // Only attempt `new Notification()` on browsers that allow it (desktop).
    // On Android Chrome this throws "Illegal constructor"; skip it there.
    const ua = navigator.userAgent || '';
    const isMobile = /Android|iPhone|iPad|Mobile/i.test(ua);
    if(!isMobile){
      try{ new Notification(title,{body:body||'',icon:NOTIF_ICON,tag:tag}); return true; }
      catch(e){ console.warn('new Notification failed', e); }
    }
    return false;
  },
  async test(){
    if(Notification.permission!=='granted') return toast('ابتدا اعلان‌ها را فعال کنید','err');
    await this._testWizard();
  },
  async poll(){
    if(Notification.permission!=='granted') return;
    let d; try{ d=await api('/api/notifications/pending'); }catch{ return; }
    const items=d.items||[]; if(!items.length) return;
    const flat=[];
    for(const n of items){ for(const e of (n.events||[])) flat.push({n,e}); }
    flat.sort((a,b)=>{
      const ka=(a.e.date_str||'')+(a.e.time_str||'');
      const kb=(b.e.date_str||'')+(b.e.time_str||'');
      return ka<kb?-1:ka>kb?1:0;
    });
    const acked=new Set();
    for(let i=0;i<flat.length;i++){
      const {n,e}=flat[i];
      const ttl = n.label ? ('مرسوله «'+n.label+'»') : ('مرسوله '+(n.tracking_number||n.parcel_id));
      const when = [e.date_str,e.time_str].filter(Boolean).join(' ');
      await this.show(ttl, (when?when+' — ':'')+(e.description||''), {
        tag:'parcel-'+n.parcel_id+'-ev-'+e.id, url:'/parcel/'+n.parcel_id,
      });
      acked.add(n.id);
      if(i<flat.length-1) await new Promise(r=>setTimeout(r,4000));
    }
    try{ await post('/api/notifications/ack',{ids:[...acked]}); }catch{}
  },
  _ask(title, body, buttons){
    return new Promise(resolve=>{
      const old = document.getElementById('notifAsk');
      if(old) old.remove();
      const wrap = document.createElement('div');
      wrap.id = 'notifAsk';
      wrap.className = 'modal';
      wrap.style.zIndex = '1100';
      wrap.innerHTML =
        '<div class="mc" role="dialog" aria-modal="true">'+
          '<h5 style="margin:0 0 8px;color:var(--hd)">'+esc(title)+'</h5>'+
          '<p class="mut" style="margin:0 0 16px">'+esc(body)+'</p>'+
          '<div class="fl" style="justify-content:flex-end" id="notifAskBtns"></div>'+
        '</div>';
      const btnRow = wrap.querySelector('#notifAskBtns');
      buttons.forEach((label, idx)=>{
        const b=document.createElement('button');
        b.className='btn ' + (idx===0 ? 'p' : 'o');
        b.textContent=label;
        b.addEventListener('click',()=>{ wrap.remove(); resolve(idx); });
        btnRow.appendChild(b);
      });
      wrap.addEventListener('click', e=>{
        if(e.target===wrap){ wrap.remove(); resolve(buttons.length-1); }
      });
      document.body.appendChild(wrap);
    });
  },
};
NOTIF.init();

$('#umb')&&($('#umb').onclick=()=>$('.um').classList.toggle('open'));
$('#ownerNowAll')&&($('#ownerNowAll').onclick=async()=>{if(!await ask('رهگیری فوری همه مرسوله‌ها آغاز شود؟'))return;try{const r=await post('/api/owner/track_now');toast(r.message,'ok')}catch(e){toast(e.message,'err')}});
const _show=NOTIF.show.bind(NOTIF);
NOTIF.show=async(t,b,d)=>{let ok=false,why='';try{ok=await _show(t,b,d);if(!ok)why=Notification.permission!=='granted'?'permission':'browser'}catch{why='error'}
post('/api/notifications/log',{title:t,body:b||'',ok,why}).catch(()=>{});return ok};
