"""The setup page of the app (/setup). Plain form over config/profile.yaml and .env."""

SETUP_PAGE = r"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="color-scheme" content="light only"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Setup · Employment Blaster</title>
<style>
:root{--bg:#faf9f7;--panel:#fff;--ink:#1a1a1a;--muted:#6b6b6b;--line:#e4e1dc;
  --accent:#c4502a;--accent-soft:#fdf1ec;--ok:#2d6a4f;--warn:#9a6700;
  --mono:ui-monospace,"SF Mono",Menlo,monospace}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
  font:15px/1.55 ui-sans-serif,-apple-system,"Segoe UI",system-ui,sans-serif}
.wrap{max-width:860px;margin:0 auto;padding:28px 16px 80px}
header{display:flex;align-items:baseline;gap:14px;flex-wrap:wrap;margin-bottom:18px}
h1{font-size:25px;margin:0;letter-spacing:-.02em}
a{color:var(--accent)}
.sub{color:var(--muted);font-size:13px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:18px;margin-bottom:16px}
.card h2{font-size:12px;text-transform:uppercase;letter-spacing:.09em;color:var(--muted);
  margin:0 0 4px;font-weight:600}
.card p.h{margin:0 0 12px;color:var(--muted);font-size:13px}
label{display:block;font-size:12.5px;color:var(--muted);margin:10px 0 4px}
input[type=text],input[type=password],input[type=number],textarea,select{width:100%;padding:9px 11px;
  border-radius:8px;border:1px solid var(--line);background:var(--bg);color:var(--ink);font:inherit;font-size:14px}
textarea{min-height:96px;resize:vertical;font:13px/1.6 var(--mono)}
input:focus,textarea:focus{outline:2px solid var(--accent);outline-offset:-1px}
.two{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.pair{display:grid;grid-template-columns:1.3fr 1fr;gap:8px;margin-bottom:6px}
@media(max-width:640px){.two,.pair{grid-template-columns:1fr}}
button{font:inherit;font-size:14px;padding:9px 16px;border-radius:8px;cursor:pointer;
  border:1px solid var(--line);background:var(--panel);color:var(--ink)}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:550}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin-top:14px}
.chk{display:inline-flex;gap:6px;align-items:center;font-size:13.5px;color:var(--ink);margin:4px 14px 4px 0}
.chk input{width:auto}
.todo{border-left:3px solid var(--warn);padding:8px 12px;background:var(--accent-soft);border-radius:6px;font-size:13.5px}
.todo.ok{border-color:var(--ok)}
.key{border-top:1px solid var(--line);padding:12px 0}
.key:first-of-type{border-top:0}
.key b{font:13px var(--mono)}
.key .st{font-size:12px;margin-left:8px;color:var(--warn)}
.key .st.set{color:var(--ok)}
.key p{margin:4px 0 6px;font-size:13px;color:var(--muted)}
code{font:12.5px var(--mono);background:var(--bg);border:1px solid var(--line);padding:1px 5px;border-radius:5px}
#msg{font-size:13.5px}
</style></head><body><div class="wrap">
<header><h1>Setup</h1><span class="sub">Employment Blaster</span>
  <span style="margin-left:auto"><a href="/">Back to the app</a></span></header>

<div id="todo" class="todo">Loading…</div>

<div class="card" style="margin-top:16px">
  <h2>The easy way: let Claude or ChatGPT do it</h2>
  <p class="h">Open Claude or ChatGPT on this computer (the installer connects them to the app, see the README) and say
  <code>set me up</code>. It reads your CV, asks about cities, roles, experience and how you want to sound, and fills in
  everything on this page. Keys can be typed below, or pasted in that chat if you prefer.</p>
</div>

<div class="card"><h2>You</h2><p class="h">Shown on your CV and in the signature of your messages.</p>
  <div class="two">
    <div><label>Full name</label><input type="text" id="name"></div>
    <div><label>Email</label><input type="text" id="email"></div>
    <div><label>Phone</label><input type="text" id="phone"></div>
    <div><label>LinkedIn URL</label><input type="text" id="linkedin"></div>
    <div><label>City you live in</label><input type="text" id="home_city"></div>
    <div><label>Your CV (PDF) <span id="cvname"></span></label><input type="file" id="cv" accept=".pdf,.txt,.md"></div>
  </div>
</div>

<div class="card"><h2>Email signature</h2>
  <p class="h">Goes under every email: your picture, the line that describes you, your phone and your links. Name, phone, city and LinkedIn come from the card above. Empty fields are left out.</p>
  <div class="two">
    <div><label>Your role or one-line description</label><input type="text" id="title" placeholder="e.g. Data Scientist"></div>
    <div><label>Picture (any photo, it is cropped to a circle)</label><input type="file" id="sigpic" accept="image/*"></div>
    <div><label>GitHub URL (optional)</label><input type="text" id="github"></div>
    <div><label>Portfolio or website URL (optional)</label><input type="text" id="portfolio"></div>
  </div>
  <label>Preview</label>
  <div id="sigprev" style="background:#fff;border:1px solid var(--line);border-radius:8px;padding:6px 16px 16px;font:14px/1.5 Arial,sans-serif;color:#222"></div>
</div>

<div class="card"><h2>Cities</h2><p class="h">Up to 5, and you can change them whenever you want. Every time you press "Find jobs for my profile" the app looks for new companies hiring in these cities and checks the companies it already has for new roles. Five is the limit because each city is searched for each role on every run.</p>
  <div id="cities"></div>
  <label class="chk"><input type="checkbox" id="remote"> Also accept remote jobs in these countries and Europe</label>
</div>

<div class="card"><h2>Roles</h2><p class="h">Pick up to 5 from the menu. Each role comes with its department, the job titles it is matched with and the people to contact for it. Nothing else to fill in.</p>
  <div id="roles"></div>
</div>

<div class="card"><h2>Experience</h2><p class="h">Postings asking for more than this are dropped.</p>
  <div class="two"><div><label>Most years of experience a posting may ask for</label>
    <input type="number" id="years" min="0" max="20"></div></div>
  <div style="margin-top:8px">
  <label class="chk"><input type="checkbox" id="nosenior"> Drop senior, staff, lead, head, director titles</label>
  <label class="chk"><input type="checkbox" id="intern"> Internships are fine</label>
  <label class="chk"><input type="checkbox" id="ws"> Working student roles are fine</label></div>
</div>

<div class="card"><h2>Languages you can work in</h2>
  <p class="h">A posting that requires a local language you do not tick is dropped. People in a country whose language you tick are written to in that language.</p>
  <div id="langs"></div>
  <label class="chk"><input type="checkbox" id="local"> Write to people in their language when I speak it</label>
</div>

<div class="card"><h2>How your outreach should sound</h2>
  <label>Facts about you (the only things the AI may say about you)</label><textarea id="facts"></textarea>
  <label>Voice: how it should sound</label><textarea id="voice" placeholder="e.g. short, direct, no buzzwords, ask to meet in person"></textarea>
  <label>Rules: things to always or never do</label><textarea id="rules" placeholder="e.g. always open with 'How is your week going?'. Never ask to forward my application."></textarea>
  <label>Email template for everyone else. Placeholders: {first_name} {company} {role} {your_name}</label><textarea id="email_template"></textarea>
  <label>LinkedIn connection note</label><input type="text" id="linkedin_note">
</div>

<div class="row"><button class="primary" id="save">Save profile</button><span id="msg"></span></div>

<div class="card" style="margin-top:22px"><h2>Keys</h2>
  <p class="h">Stored only in the <code>.env</code> file in this folder on your computer. They are never shown again after saving, and never sent anywhere except to the service they belong to. Leave a field empty to keep what is stored. Clay is required, because it finds the people. The others are optional.</p>
  <div id="keys"></div>
  <div class="row"><button class="primary" id="savekeys">Save keys</button><span id="kmsg"></span></div>
</div>
</div>
<script>
const $=id=>document.getElementById(id);
const LANGS={en:"English",de:"German",fr:"French",es:"Spanish",it:"Italian",pt:"Portuguese",nl:"Dutch",pl:"Polish",sv:"Swedish",da:"Danish"};
let P=null;
const CAND=["name","email","phone","linkedin","home_city","title","github","portfolio"];
function esc(s){return (s??"").toString().replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]))}
async function load(){
  const r=await (await fetch("/api/setup")).json(); P=r.profile; const c=P.candidate;
  for(const k of CAND) $(k).value=c[k]||"";
  fetch("/api/setup/signature").then(x=>x.json()).then(x=>{$("sigprev").innerHTML=x.html});
  $("cvname").textContent=c.cv_file?"(saved: "+c.cv_file+")":"";
  let h=""; for(let i=0;i<5;i++){const x=P.cities[i]||{};
    h+=`<div class="pair"><input type="text" class="city" placeholder="City" value="${esc(x.city)}"><input type="text" class="country" placeholder="Country" value="${esc(x.country)}"></div>`}
  $("cities").innerHTML=h;
  const known=new Set(r.role_menu.flatMap(g=>g.roles));
  h=""; for(let i=0;i<5;i++){const cur=(P.roles[i]||{}).name||"";
    h+=`<select class="role" style="margin-bottom:6px"><option value="">Role ${i+1}: none</option>`+
      (cur&&!known.has(cur)?`<option selected value="${esc(cur)}">${esc(cur)} (custom)</option>`:"")+
      r.role_menu.map(g=>`<optgroup label="${esc(g.label)}">`+g.roles.map(n=>`<option ${n===cur?"selected":""} value="${esc(n)}">${esc(n)}</option>`).join("")+`</optgroup>`).join("")+`</select>`}
  $("roles").innerHTML=h;
  $("remote").checked=!!P.remote.accept;
  const e=P.experience; $("years").value=e.max_years_required??3; $("nosenior").checked=!!e.exclude_senior_titles;
  $("intern").checked=!!e.accept_internships; $("ws").checked=!!e.accept_working_student;
  $("langs").innerHTML=Object.entries(LANGS).map(([k,v])=>`<label class="chk"><input type="checkbox" class="lang" value="${k}" ${P.languages.speaks.includes(k)?"checked":""}> ${v}</label>`).join("");
  const o=P.outreach; $("local").checked=!!o.write_in_local_language;
  for(const k of ["facts","voice","rules","email_template","linkedin_note"]) $(k).value=o[k]||"";
  todo(r.status);
  $("keys").innerHTML=r.keys.map(k=>`<div class="key"><b>${k.name}</b><span class="st ${k.set?"set":""}">${k.set?"saved":(k.required?"required, not set":"not set")}</span>
    <p>${esc(k.what_for)}</p><p><b style="font:inherit;color:var(--ink)">Where to get it:</b> ${esc(k.where_to_get_it)}</p>
    <input type="${/ADDRESS|USER|URL/.test(k.name)?"text":"password"}" data-key="${k.name}" autocomplete="off" placeholder="${k.set?"leave empty to keep the saved value":(k.name==="ANTHROPIC_API_KEY"?"sk-ant-... optional, Sonnet is fine. Empty = Claude writes for you":"paste here")}"></div>`).join("");
}
function todo(s){const t=$("todo");
  if(s.ready){t.className="todo ok";t.innerHTML="Profile complete. <a href='/'>Open the app</a> and press <b>Find jobs for my profile</b>, or paste links."}
  else{t.className="todo";t.innerHTML="Still missing: "+s.still_missing.map(esc).join("; ")+"."}}
$("save").onclick=async()=>{
  const cities=[...document.querySelectorAll("#cities .pair")].map(p=>({city:p.querySelector(".city").value.trim(),country:p.querySelector(".country").value.trim()})).filter(x=>x.city);
  const roles=[...new Set([...document.querySelectorAll("#roles select.role")].map(x=>x.value).filter(Boolean))].map(name=>({name}));
  const body={candidate:Object.fromEntries(CAND.map(k=>[k,$(k).value.trim()])),
    cities,roles,remote:{accept:$("remote").checked},
    experience:{max_years_required:+$("years").value||0,exclude_senior_titles:$("nosenior").checked,accept_internships:$("intern").checked,accept_working_student:$("ws").checked},
    languages:{speaks:[...document.querySelectorAll(".lang:checked")].map(x=>x.value)},
    outreach:Object.assign({write_in_local_language:$("local").checked},Object.fromEntries(["facts","voice","rules","email_template","linkedin_note"].map(k=>[k,$(k).value])))};
  const f=$("cv").files[0];
  if(f){const fd=new FormData();fd.append("file",f);const u=await (await fetch("/api/setup/cv",{method:"POST",body:fd})).json();
    if(u.error){$("msg").textContent=u.error;return}}
  const sp=$("sigpic").files[0];
  if(sp){const fd=new FormData();fd.append("file",sp);const u=await (await fetch("/api/setup/signature-picture",{method:"POST",body:fd})).json();
    if(u.error){$("msg").textContent=u.error;return} $("sigpic").value="";}
  const r=await (await fetch("/api/setup/profile",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)})).json();
  $("msg").textContent=r.error?("Not saved: "+r.error):"Saved."; if(!r.error) load();
};
$("savekeys").onclick=async()=>{
  const body={}; document.querySelectorAll("[data-key]").forEach(i=>{if(i.value.trim()) body[i.dataset.key]=i.value.trim()});
  const r=await (await fetch("/api/setup/keys",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)})).json();
  $("kmsg").textContent=r.error?r.error:(r.saved.length?("Saved: "+r.saved.join(", ")):"Nothing to save."); load();
};
load();
</script></body></html>
"""
