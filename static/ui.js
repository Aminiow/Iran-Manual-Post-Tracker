function ask(text){return new Promise(done=>{const w=document.createElement('div');w.className='modal';w.innerHTML='<div class="mc"><p></p><div class="fl"><button type="button" class="btn p">بله</button><button type="button" class="btn o">خیر</button></div></div>';w.querySelector('p').textContent=text;const[y,n]=w.querySelectorAll('button');y.onclick=()=>{w.remove();done(true)};n.onclick=()=>{w.remove();done(false)};document.body.append(w)})}
document.addEventListener('submit',async e=>{const f=e.target;if(!f.dataset.confirm)return;e.preventDefault();if(await ask(f.dataset.confirm))f.submit()},true);
addEventListener('DOMContentLoaded',()=>{let last,polling;const light=document.getElementById('light');
const set=c=>light&&(light.className='light '+c);
async function got(s){set(s.ok?'good':'warn');if(last&&s.v!==last){const d=new DOMParser().parseFromString(await(await fetch(location.href)).text(),'text/html');const fresh=d.querySelectorAll('[data-live]');document.querySelectorAll('[data-live]').forEach((el,i)=>fresh[i]&&(el.innerHTML=fresh[i].innerHTML))}last=s.v}
function poll(){if(polling)return;polling=setInterval(async()=>{try{const r=await fetch('/api/live');r.ok?got(await r.json()):set('warn')}catch{set('off')}},4000)}
function connect(){let opened=false;const ws=new WebSocket(location.origin.replace('http','ws')+'/ws');ws.onmessage=e=>{opened=true;clearInterval(polling);polling=0;got(JSON.parse(e.data))};ws.onclose=()=>{if(!opened)return poll();set('off');setTimeout(connect,3000)};}
connect()});
