from pathlib import Path
from PIL import Image,ImageDraw,ImageFont
import numpy as np,base64,io
d=Path('artifacts/ventilation-floor-2')
# id, symbol x/y, printed label x/y
L=[(156,92,54,92,87),(155,214,54,214,85),(154,327,52,327,87),(153,378,69,378,101),(152,523,59,523,88),(151,571,78,570,55),(157,93,143,54,141),(158,93,214,54,214),(159,241,193,242,166),(160,308,193,308,166),(161,368,193,368,166),(162,93,312,92,341),(163,93,401,92,431),(164,187,401,187,374),(165,144,500,174,500),(166,86,566,52,577),(167,187,566,155,577),(168,364,534,364,562),(169,86,650,86,680),(170,184,654,184,680),(171,140,775,140,803),(172,327,775,327,802),(173,253,863,253,888),(174,325,675,360,675),(175,511,691,511,718),(176,613,691,613,717),(177,534,555,534,586),(178,633,563,633,594)]
R=[(47,634,127,634,158),(48,746,127,746,158),(49,853,198,886,198),(50,850,310,886,311),(51,854,451,887,452),(52,854,566,887,565),(53,854,705,887,705),(54,854,821,888,820),(55,745,849,745,882),(56,650,849,650,882),(57,490,849,490,882),(58,395,849,395,882),(59,252,850,252,882),(60,134,850,134,882),(61,112,724,112,756),(409,288,423,326,425),(410,288,605,326,605),(411,240,724,240,756),(412,440,709,440,741),(413,661,777,704,776),(414,776,669,789,701),(415,673,685,711,685),(416,735,592,774,592),(417,592,591,615,621),(418,745,484,745,518),(419,649,484,649,518),(420,489,537,527,537),(421,470,371,470,404),(422,578,306,578,338),(423,736,333,778,332),(424,713,236,752,237)]
C=[(62,885,799,886,757),(63,866,543,866,501),(64,829,328,894,326),(65,886,245,886,204),(66,989,94,1057,92),(67,793,465,792,422),(68,700,465,699,422),(69,491,465,486,422),(70,397,465,395,422),(71,260,210,258,168),(72,453,328,383,326),(73,319,543,315,501),(74,319,799,321,757)]
plan=Image.new('RGB',(1960,1060),'white'); pts=[]
for f,rows,s,ox,oy,bg in [('2.bmp',C,.735,428,0,(240,128,32)),('l2.bmp',L,1,0,7,(255,255,255)),('r2.PNG',R,.81,1000,-71,(216,216,216))]:
 im=Image.open(d/'sources'/f).convert('RGB'); dr=ImageDraw.Draw(im)
 for n,x,y,a,b in rows:
  if rows is C: dr.rectangle((x-35,y-29,x+35,y+42),fill=bg);dr.rectangle((a-28,b-10,a+28,b+10),fill=bg)
  else:
   v=n in [157,158,159,160,161,162,163,164,165,166,167,169,174,177,178,49,50,51,52,53,54,409,410,413,415,416,423,424]
   wx,wy=(26,23) if v else (23,23)
   dr.rectangle((x-wx,y-wy,x+wx,y+wy),fill=bg);dr.rectangle((a-17,b-9,a+17,b+10),fill=bg)
  pts.append((n,round(ox+x*s),round(oy+y*s),'AS '+str(n) if rows is C else str(n)))
 arr=np.asarray(im).astype(float);diff=np.max(abs(arr-bg),axis=2);g=(255-np.minimum(217,diff*(3 if rows is C else 1.4))).astype('uint8');im=Image.fromarray(g).convert('RGB')
 if rows is L: im=im.crop((24,0,679,940));ox+=24
 if rows is R: im=im.crop((45,0,936,940));ox+=round(45*s)
 if rows is C: im=im.crop((300,0,870,919));ox+=round(300*s)
 im=im.resize((round(im.width*s),round(im.height*s)),Image.Resampling.LANCZOS);plan.paste(im,(ox,oy+85))
plan=plan.crop((0,0,1760,1036));plan.save(d/'floor-2-base.png')
b=io.BytesIO();plan.save(b,format='PNG')
svg='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1760 1036"><image width="1760" height="1036" href="data:image/png;base64,'+base64.b64encode(b.getvalue()).decode()+'"/>'
draw=ImageDraw.Draw(plan);font=ImageFont.truetype('arialbd.ttf',15)
for n,x,y,code in pts:
 y+=85;svg+=f'<a href="#unit-{n}" aria-label="Fankoil {code}"><title>Fankoil {code}</title><rect x="{x-14}" y="{y-12}" width="28" height="24" rx="5" fill="white" fill-opacity=".88"/><text x="{x}" y="{y+5}" text-anchor="middle" font-family="Arial" font-size="15" font-weight="bold">{n}</text></a>';draw.rectangle((x-14,y-10,x+14,y+10),fill='white');draw.text((x,y),str(n),font=font,anchor='mm',fill='#192536')
svg+='</svg>';plan.save(d/'floor-2.png')
(d/'preview.html').write_text('<meta charset=utf-8><meta name="viewport" content="width=device-width,initial-scale=1"><title>2-ci mərtəbə · Havalandırma</title><style>body{font:16px Arial;margin:1rem;color:#192536}svg{width:100%}a:hover rect,a:focus rect{fill:#a6e4dc}dialog{border:1px solid #999;border-radius:8px}</style><h2>2-ci mərtəbə · Havalandırma</h2>'+svg+'<dialog><h2></h2><p>2-ci mərtəbə</p><button>Plana qayıt</button></dialog><script>const dlg=document.querySelector("dialog");document.querySelectorAll("svg a").forEach(a=>a.onclick=e=>{e.preventDefault();dlg.querySelector("h2").textContent=a.getAttribute("aria-label");dlg.showModal()});dlg.querySelector("button").onclick=()=>dlg.close()</script>',encoding='utf8')
print(len(pts))
