(()=>{const t=document.querySelector('meta[name=csrf]').content,f=window.fetch;
let out=false;const open=['/login','/register','/guest','/forgot'];
window.fetch=(u,o={})=>{if(out&&String(u).startsWith('/api/'))return Promise.resolve(new Response('{}',{status:401}));if(o.method&&o.method!=='GET'){o.headers=new Headers(o.headers||{});o.headers.set('X-CSRF',t)}return f(u,o).then(r=>{if(r.status===401&&!out){out=true;if(!open.includes(location.pathname)&&!location.pathname.startsWith('/reset'))location.href='/login'}return r})};
document.addEventListener('submit',e=>{if(e.target.method==='post'&&!e.target.querySelector('[name=_csrf]')){const i=document.createElement('input');i.type='hidden';i.name='_csrf';i.value=t;e.target.append(i)}},true)})();
