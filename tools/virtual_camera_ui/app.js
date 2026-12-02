'use strict';
const pages=['overview','hardware','apps','log'];
const labels=['启动检查','硬件配置','应用测试','运行日志'];
let active=0, state=null, busy=false;
function page(index){active=(index+pages.length)%pages.length;pages.forEach((id,i)=>document.getElementById(id).hidden=i!==active);document.querySelectorAll('nav button').forEach((b,i)=>b.classList.toggle('selected',i===active));document.getElementById('page-label').textContent=labels[active];}
document.querySelectorAll('[data-page]').forEach(b=>b.addEventListener('click',()=>page(pages.indexOf(b.dataset.page))));
document.querySelectorAll('[data-move]').forEach(b=>b.addEventListener('click',()=>page(active+Number(b.dataset.move))));
document.getElementById('select').addEventListener('click',()=>page(active));
document.addEventListener('keydown',e=>{if(e.key==='Escape'){page(0);return;}if(['ArrowLeft','ArrowUp','ArrowRight','ArrowDown'].includes(e.key)){e.preventDefault();page(active+(['ArrowLeft','ArrowUp'].includes(e.key)?-1:1));}if(e.key==='Enter' && e.target===document.body)page(active);});
const messages={warm_storage_irq_wait:['存储驱动等候复位中断后，看门狗复位','已记录原驱动的中断等待位置。'],warm_storage_abort:['存储驱动恢复时遇到访问异常','内核已进入 mumindrv。'],checkpoint_replayed:['已重放设备恢复点','已核对恢复的寄存器、内存和看门狗复位。'],warm_watchdog:['内核已恢复，随后看门狗复位','4.01 原内核已进入 syscore_resume。'],kernel_resumed:['内核已恢复','4.01 原内核已进入 syscore_resume。'],warm_fault:['休眠恢复遇到处理器异常','已保存原内核的第一份异常报告。'],gpu_blocked:['等待 GPU 执行首批命令','已取到命令。当前模型停在执行前，窗口首帧尚未产生。'],stopped_by_user:['已停止实验','本次记录已保留。重新启动会创建新的实验进程。'],probe_incomplete:['启动检查尚未完成','在本次观察时限内未完成检查；不视为通过。'],off:['等待开机','按右上方的启动键，运行固件启动检查。'],running:['正在运行原版固件','正在读取本次启动的实际输出。'],probe_finished:['本轮启动检查结束','已记录驱动状态；完整 Android 和应用启动仍未通过。'],stopped_at_error:['固件停在原始错误','断言和错误处理保持启用。可切换到日志查看停点。'],host_error:['实验进程未完成','启动条件或实验进程发生错误，请检查本次日志目录。']};
function render(s){state=s;const running=s.running;const [title,detail]=messages[s.state]||messages.off;document.getElementById('boot-title').textContent=title;document.getElementById('boot-detail').textContent=detail;document.getElementById('session-title').textContent=title;document.getElementById('session-detail').textContent=s.session?'记录编号：'+s.session:'每次启动使用独立进程和新的日志目录，最长观察 150 秒。';document.getElementById('running').textContent=running?'运行中':'待机';document.getElementById('power').innerHTML=running?'停止 <span>⏻</span>':'启动 <span>⏻</span>';document.getElementById('power').setAttribute('aria-label',running?'停止模拟器':'启动模拟器');document.getElementById('power').disabled=busy;document.getElementById('activity').classList.toggle('active',running);for(const [key,name] of [['linux','Linux'],['ulogio','日志服务'],['dmm','DMM']]){const el=document.getElementById(key);el.textContent=(s[key]?'✓ ':'○ ')+name;el.classList.toggle('passed',s[key]);}document.getElementById('serial').textContent=s.log||'启动后显示固件日志。';
  document.getElementById('warm-boot').disabled=running||busy;
  document.getElementById('checkpoint').disabled=running||busy;
  document.getElementById('cpu-profile').textContent=(s.resume?.configured_cpus===4||s.checkpoint?.verified_cpus===4)?'社区四核 Cortex-A5':'Cortex-A5 · 冷启动配置为 1 核';
  if(s.mode==='checkpoint' && s.checkpoint?.state==='checkpoint_replayed'){
    const c=s.checkpoint;
    document.getElementById('boot-detail').textContent='保存时剩余 '+(c.wdt_remaining_us/1000).toFixed(1)+' 毫秒，重放后 '+(c.qmp_elapsed_us/1000).toFixed(1)+' 毫秒收到复位事件。';
    document.getElementById('session-detail').textContent=(c.created?'本次新建':'复用本机保存的')+'恢复点 · 四核寄存器、1 GiB DDR 和 7 项设备读数一致。';
    document.getElementById('serial').textContent=JSON.stringify(c,null,2);
  }
  if(s.mode==='warm' && s.resume?.engine){
    const report=s.resume;
    document.getElementById('serial').textContent=JSON.stringify(report,null,2);
    if(report.state==='kernel_resumed'){
      document.getElementById('session-detail').textContent='已恢复原栈 '+report.saved_sp+'，返回 '+report.saved_caller+'。';
      document.getElementById('boot-detail').textContent='进入 syscore_resume'+(report.new_warmboot?'，本次日志写入 WARMBOOT。':'。');
      const transfer=report.broadcast;
      if(transfer?.returned_pages){
        let detail='原内核完成 '+transfer.returned_pages.toLocaleString('zh-CN')+' 页地址转换清理。';
        if(transfer.four_online) detail+='四个核心均已上线。';
        else if(Number.isInteger(transfer.online_mask_after)){
          const online=[0,1,2,3].filter(cpu=>transfer.online_mask_after & (1<<cpu));
          detail+='最后一次采样有 '+online.length+' 个核心在线。';
        }
        else if(transfer.cpu1_entered_kernel) detail+='第二个核心已进入内核启动函数。';
        else if(transfer.requested_cpu===1) detail+='主核心已请求启动第二个核心。';
        else if(transfer.enabling_cpus) detail+='已开始恢复其他核心。';
        if(s.state==='warm_storage_irq_wait'){
          const wait=report.nand_samples.irq_wait;
          detail+='存储复位状态 0x'+wait.status.toString(16)+'，中断使能 0x'+wait.enable.toString(16)+'。';
        }
        document.getElementById('boot-detail').textContent=detail;
      }
    }
  }
  if(s.mode==='warm' && s.resume?.fault){
    const f=s.resume.fault;
    document.getElementById('boot-detail').textContent=f.kind+' · 0x'+f.address.toString(16);
    document.getElementById('session-detail').textContent='原厂恢复入口 '+s.resume.image.entry+'，已载入 '+s.resume.image.sections+' 个内存区段。';
    document.getElementById('serial').textContent=JSON.stringify(s.resume,null,2);
  }
  document.getElementById('gles-status').textContent=s.gles?'已加载':'待采样';
  const decoder=s.community_decoder;
  const compared={agrees:'逐条一致',differs:'内容不一致',unavailable:'读取失败',incomplete:'命令不完整',outside_capture_range:'超出范围',unobserved:'未取到命令'};
  document.getElementById('community-status').textContent=compared[decoder?.state] || '待核对';
  const buffers=s.window_buffers;
  const windowStates={not_listed:'驱动尚未列出管理区',unavailable:'未取得有效采样',invalid_range:'内存区间异常',ambiguous:'管理区待核对',unsampled:'待采样'};
  document.getElementById('window-status').textContent=buffers?.state==='observed' ? buffers.slots.length+' 个活动缓冲' : (windowStates[buffers?.state] || '待采样');
  const batch=s.submission;
  document.getElementById('gpu-batch').textContent=batch?batch.units+' 组 / '+batch.size+' 字节':'待采样';
  document.getElementById('irq-count').textContent=s.gpu_interrupts==null?'待采样':s.gpu_interrupts+' 次';
  document.getElementById('medium-status').textContent=s.nand_base_unchanged==null?'待校验':s.nand_base_unchanged?'校验一致':'校验失败';
  document.getElementById('batch-details').hidden=!batch;
  const list=document.getElementById('gpu-commands');
  list.replaceChildren(...(batch?.commands || []).map(command=>{
    const row=document.createElement('li');
    row.textContent=command.register+' ← '+command.value;
    return row;
  }));
  if(s.input_error) document.getElementById('notice').textContent=s.input_error;
}
async function refresh(){try{const r=await fetch('/api/status');if(!r.ok)throw Error('无法读取控制台状态');render(await r.json());}catch(e){document.getElementById('notice').textContent=e.message;document.getElementById('power').disabled=true;}}
async function startOrStop(path){
  if(!state||busy)return;
  busy=true;
  document.getElementById('power').disabled=true;
  document.getElementById('warm-boot').disabled=true;
  document.getElementById('checkpoint').disabled=true;
  document.getElementById('notice').textContent='';
  try{
    const response=await fetch(path,{method:'POST',headers:{'X-Console-Token':state.token}});
    const update=await response.json();
    if(!response.ok)throw Error(update.error);
    render(update);
  }catch(error){
    document.getElementById('notice').textContent=error.message;
  }finally{
    busy=false;
    await refresh();
  }
}
document.getElementById('power').addEventListener('click',()=>startOrStop(state?.running?'/api/stop':'/api/start-native'));
document.getElementById('warm-boot').addEventListener('click',()=>startOrStop('/api/start-warm'));
document.getElementById('checkpoint').addEventListener('click',()=>startOrStop('/api/checkpoint'));
refresh();setInterval(refresh,1500);
