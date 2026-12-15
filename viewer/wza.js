// Разбор TRUMPF WZA в браузере. Та же структура, что в truprep/wza.py.
function md5hex(buf){
  // MD5 (RFC 1321) по массиву байт, верхний регистр
  const K=new Int32Array(64),S=[7,12,17,22,5,9,14,20,4,11,16,23,6,10,15,21];
  for(let i=0;i<64;i++)K[i]=Math.floor(Math.abs(Math.sin(i+1))*4294967296)|0;
  const n=buf.length,len=((n+8>>6)+1)*16,W=new Int32Array(len);
  for(let i=0;i<n;i++)W[i>>2]|=buf[i]<<(i%4*8);
  W[n>>2]|=0x80<<(n%4*8);W[len-2]=n*8;W[len-1]=Math.floor(n/536870912);
  let a=1732584193,b=-271733879,c=-1732584194,d=271733878;
  for(let i=0;i<len;i+=16){
    let A=a,B=b,C=c,D=d;
    for(let j=0;j<64;j++){
      let f,g,r=j>>4;
      if(r===0){f=(B&C)|(~B&D);g=j}
      else if(r===1){f=(D&B)|(~D&C);g=(5*j+1)%16}
      else if(r===2){f=B^C^D;g=(3*j+5)%16}
      else{f=C^(B|~D);g=7*j%16}
      const t=D;D=C;C=B;
      const x=(A+f+K[j]+W[i+g])|0,s=S[r*4+j%4];
      B=(B+((x<<s)|(x>>>(32-s))))|0;A=t;
    }
    a=(a+A)|0;b=(b+B)|0;c=(c+C)|0;d=(d+D)|0;
  }
  return [a,b,c,d].map(v=>{let s='';for(let k=0;k<4;k++)s+=((v>>>(k*8))&255).toString(16).padStart(2,'0');return s}).join('').toUpperCase();
}

function parseWZA(ab){
  const u8=new Uint8Array(ab),dv=new DataView(ab),N=u8.length;
  const txt=(p,l)=>String.fromCharCode(...u8.subarray(p,p+l));
  if(txt(0,8)!=='SiAMODeL')throw new Error('Это не файл WZA: нет сигнатуры SiAMODeL');
  const dec=new TextDecoder('windows-1251');
  const cstr=p=>{let e=p;while(u8[e])e++;return [dec.decode(u8.subarray(p,e)),e+1]};
  const want=txt(N-32,32),got=md5hex(u8.subarray(0,N-32));
  const hlen=dv.getUint32(12,true);let p=16;const hend=16+hlen;
  const w={version:dv.getUint32(8,true),checksumOk:want===got,parts:[],layers:[]};
  [w.jobName,p]=cstr(p);
  w.headerValue=dv.getFloat64(p,true);w.thickness=dv.getFloat32(p+8,true);
  const nL=dv.getUint32(p+12,true),nP=dv.getUint32(p+16,true);p+=20;
  for(let i=0;i<nP;i++){const idx=dv.getUint32(p,true);let nm;[nm,p]=cstr(p+4);w.parts.push({index:idx,name:nm})}
  [w.comment,p]=cstr(p);
  if(p!==hend)throw new Error('Заголовок разобран не полностью');
  const body=dv.getUint32(p,true);p+=4;
  if(p+body!==N-32)throw new Error('Длина данных не совпадает с размером файла');
  const st={S:null,P:null,F:null,G:null};
  for(let li=0;li<nL;li++){
    if(txt(p,3)!=='SLC')throw new Error('Слой '+li+': нет метки SLC');
    const lend=p+7+dv.getUint32(p+3,true);p+=7;const L=[];
    while(p<lend){
      if(txt(p,3)!=='WRZ')throw new Error('Слой '+li+': нет метки WRZ');
      const idx=dv.getUint32(p+3,true),pend=p+11+dv.getUint32(p+7,true);p+=11;
      while(p<pend){
        const t=String.fromCharCode(u8[p]);
        if(t==='S'||t==='P'||t==='F'){st[t]=dv.getFloat32(p+1,true);p+=5}
        else if(t==='G'){st.G=dv.getUint32(p+1,true);p+=5}
        else if(t==='M'||t==='H'){
          const n=dv.getUint32(p+1,true),pts=new Float32Array(n*2);
          for(let k=0;k<n*2;k++)pts[k]=dv.getFloat32(p+5+4*k,true);
          L.push({part:idx,tag:t,g:st.G,speed:st.S,power:st.P,focus:st.F,pts});p+=5+8*n;
        }else throw new Error('Слой '+li+': неизвестная запись «'+t+'»');
      }
      if(p!==pend)throw new Error('Слой '+li+': блок детали вышел за свою длину');
    }
    w.layers.push(L);
  }
  return w;
}

// Что означает каждая группа траекторий (по файлам CAMbridge для TruPrint 1000)
function kindOf(r){
  if(r.tag==='H')return 'hatch';
  if(r.g===301)return 'support';
  return 'contour';
}

function summarize(w){
  const ex=new Map(),bb=[Infinity,Infinity,-Infinity,-Infinity],prof=[],issues=[];
  let contours=0,hatch=0,firstPart=-1;
  w.layers.forEach((L,li)=>{
    let sup=0,part=0;
    for(const r of L){
      const p=r.pts,n=p.length/2;let len=0;
      if(r.tag==='M'){
        contours++;
        for(let k=1;k<n;k++)len+=Math.hypot(p[2*k]-p[2*k-2],p[2*k+1]-p[2*k-1]);
        if(n<3||p[0]!==p[2*n-2]||p[1]!==p[2*n-1])issues.push('Слой '+(li+1)+': незамкнутый контур');
      }else{
        hatch+=n>>1;if(n%2)issues.push('Слой '+(li+1)+': нечётное число точек штриховки');
        for(let k=0;k+1<n;k+=2)len+=Math.hypot(p[2*k+2]-p[2*k],p[2*k+3]-p[2*k+1]);
      }
      for(let k=0;k<n;k++){const x=p[2*k],y=p[2*k+1];if(x<bb[0])bb[0]=x;if(y<bb[1])bb[1]=y;if(x>bb[2])bb[2]=x;if(y>bb[3])bb[3]=y}
      const kd=kindOf(r);if(kd==='support')sup+=len;else{part+=len;if(firstPart<0)firstPart=li}
      const key=[kd,r.g,r.speed,r.power,r.focus].join('|');
      const e=ex.get(key)||{kind:kd,g:r.g,speed:r.speed,power:r.power,focus:r.focus,count:0,len:0};
      e.count++;e.len+=len;ex.set(key,e);
    }
    prof.push([sup,part]);
  });
  const R=Math.max(Math.hypot(bb[0],bb[1]),Math.hypot(bb[2],bb[3]),Math.hypot(bb[0],bb[3]),Math.hypot(bb[2],bb[1]));
  if(R>49.25)issues.push('Траектории выходят за платформу Ø98,5 мм (радиус '+R.toFixed(1)+' мм)');
  return {contours,hatch,bbox:bb,radius:R,profile:prof,firstPart,issues:[...new Set(issues)].slice(0,20),exposure:[...ex.values()].sort((a,b)=>b.len-a.len)};
}

if(typeof module!=='undefined')module.exports={parseWZA,summarize,md5hex,kindOf};
