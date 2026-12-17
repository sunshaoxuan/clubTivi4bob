const test=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');const fs=require('node:fs');const path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../account_web.js'),'utf8');
async function fixture({enabled=true,loggedIn=false,confirm=true,loginFails=false,ticketTarget=null,admin=false}={}){
 const calls=[],scripts=[],prompts=[],elements=new Map();let user=loggedIn?{id:'synthetic-user',email:'qa@example.invalid'}:null;
 const counters={signIn:0,signOut:0,persistence:null};
 function element(id){if(!elements.has(id))elements.set(id,{id,hidden:false,disabled:false,value:'',textContent:'',reportValidity:()=>true});return elements.get(id);}
 const auth={setPersistence:async p=>{counters.persistence=p},signInWithPopup:async()=>{counters.signIn++;return {user:{email:'google@example.invalid',getIdToken:async()=>'synthetic-only-token'}}},signOut:async()=>{counters.signOut++}};
 const fb={initializeApp:()=>({auth:()=>auth}),auth:{Auth:{Persistence:{NONE:'none'}},GoogleAuthProvider:function(){this.setCustomParameters=()=>{}}}};
 const context={document:{getElementById:element,querySelectorAll:()=>['send','verify','google','link','logout'].map(element),
   createElement:()=>({}),head:{append:s=>{scripts.push(s.src);setImmediate(()=>s.onload());}}},
   firebase:fb,window:{location:{pathname:admin?'/admin/account-link':'/account'},confirm:text=>{prompts.push(text);return confirm;}},console,
   fetch:async(url,opts)=>{const body=opts.body?JSON.parse(opts.body):null;calls.push({url,body});let code=200,result={};
    if(url.endsWith('/'+(admin?'firebase':'google-web')+'/config')){if(!enabled){code=503;result={detail:'firebase_unconfigured'}}else result={projectId:'synthetic-project'};}
    else if(url.endsWith('/me')){if(!user){code=401;result={detail:'login_required'}}else result=user;}
    else if(url.endsWith('/'+(admin?'firebase':'google-web')+'/link/start'))result={ticket:'a'.repeat(32),target:ticketTarget||{id:user?.id,email:user?.email}};
    else if(url.endsWith('/'+(admin?'firebase':'google-web')+'/login')){if(loginFails){code=409;result={detail:'firebase_link_required'}}else user={id:'synthetic-user',email:'qa@example.invalid'};}
    else if(url.endsWith('/email/verify'))user={id:'synthetic-user',email:'qa@example.invalid'};
    else if(url.endsWith('/logout'))user=null;
    return {ok:code<400,json:async()=>result};}
 };
 vm.runInNewContext(source,context);await settle();return {calls,scripts,prompts,counters,el:element,context};
}
async function settle(){for(let i=0;i<10;i++)await new Promise(setImmediate);}

test('disabled configuration leaves email login available and loads no Google SDK',async()=>{
 const f=await fixture({enabled:false});assert.equal(f.el('google').hidden,true);assert.deepEqual(f.scripts,[]);
 f.el('email').value='qa@example.invalid';f.el('code').value='123456';f.el('email-form').onsubmit({preventDefault(){}});await settle();
 assert.equal(f.el('status').textContent,'已注册成功，等待数据包同步');assert.equal(f.el('profile').hidden,false);
});
test('unbound Google identity never triggers implicit link and always clears SDK identity',async()=>{
 const f=await fixture({loginFails:true});await f.el('google').onclick();
 assert.equal(f.counters.persistence,'none');assert.equal(f.counters.signOut,1);
 assert.equal(f.calls.filter(c=>c.url.includes('/link/')).length,0);
 assert.match(f.el('status').textContent,/邮箱验证/);
});
test('cancelled explicit confirmation never posts the token for linking',async()=>{
 const f=await fixture({loggedIn:true,confirm:false});await f.el('link').onclick();
 assert.equal(f.calls.filter(c=>c.url.endsWith('/google-web/link/confirm')).length,0);assert.equal(f.counters.signOut,1);
});
test('explicit confirmation binds a ticket and clears temporary provider identity',async()=>{
 const f=await fixture({loggedIn:true});await f.el('link').onclick();
 const post=f.calls.find(c=>c.url.endsWith('/google-web/link/confirm'));
 assert.equal(post.body.confirm,true);assert.equal(post.body.ticket,'a'.repeat(32));assert.equal(f.counters.signOut,1);
 assert.equal(f.el('status').textContent,'Google 账号已关联。');
});
test('busy guard prevents duplicate concurrent login and logout clears profile',async()=>{
 const f=await fixture();await Promise.all([f.el('google').onclick(),f.el('google').onclick()]);
 assert.equal(f.counters.signIn,1);assert.equal(f.calls.filter(c=>c.url.endsWith('/google-web/login')).length,1);
 await f.el('logout').onclick();assert.equal(f.el('profile').hidden,true);assert.equal(f.el('status').textContent,'已退出登录。');
});

test('confirmation names the authoritative ticket target after another tab changes account',async()=>{
 const f=await fixture({loggedIn:true,ticketTarget:{id:'other-user',email:'other-tab@example.invalid'}});
 await f.el('link').onclick();
 assert.equal(f.prompts.length,1);assert.match(f.prompts[0],/other-tab@example\.invalid/);
 assert.doesNotMatch(f.prompts[0],/BobTV 账号 qa@example\.invalid/);
 assert.equal(f.calls.filter(c=>c.url.endsWith('/google-web/link/confirm')).length,1);
});

 test('admin migration page selects only the existing administrator API',async()=>{
 const f=await fixture({admin:true,loggedIn:true});await f.el('link').onclick();
 assert.ok(f.calls.some(c=>c.url.endsWith('/firebase/config')));
 assert.ok(f.calls.some(c=>c.url.endsWith('/firebase/link/confirm')));
 assert.equal(f.calls.filter(c=>c.url.includes('/google-web/')).length,0);
 });
