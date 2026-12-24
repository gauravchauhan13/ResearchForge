import {useEffect, useRef, useState} from 'react'
import ArtifactIntegrity from './ArtifactIntegrity'

function post(url,data){
  return postJSON(url,JSON.stringify(data))
}

async function postJSON(url,body){
  const response=await fetch(url,{
    method:'POST',headers:{'Content-Type':'application/json'},body
  })
  if(!response.ok && !response.headers.get('content-type')?.includes('application/json')){
    throw Error(`Request failed (HTTP ${response.status}). Retry or reload the project.`)
  }
  const value=await response.json()
  if(!response.ok){
    const detail=value.detail
    const issue=Array.isArray(detail) && detail[0]
    throw Error(issue ? `${issue.loc.slice(1).join('.') || 'Input'} — ${issue.msg}` : detail || 'Request failed.')
  }
  return value
}

function Fields({values}){
  return <dl className="constraints">
    {Object.entries(values).map(([key,value])=>
      <div key={key}><dt>{key.replaceAll('_',' ')}</dt><dd>{value}</dd></div>
    )}
  </dl>
}

const declarationLabels={
  repository:'Repository URL',commit:'Full commit hash',architecture:'Architecture',
  hardware:'Hardware',execution_reference:'External run reference'
}

function EvidenceDownload({manifest,base}){
  const {experiment_id:id,revision,reported_result:report}=manifest
  const [status,setStatus]=useState('')
  const [error,setError]=useState('')
  const pending=useRef(null)
  useEffect(()=>()=>pending.current?.abort(),[])

  async function download(event){
    const button=event.currentTarget
    const controller=new AbortController()
    pending.current=controller
    // A collapsed experiment remains mounted when another is registered.
    const cancelHidden=()=>{
      if(button.closest('details:not([open])')){
        controller.abort()
        setStatus('')
      }
    }
    document.addEventListener('toggle',cancelHidden,true)
    setError('')
    setStatus('Preparing evidence…')
    try {
      const response=await fetch(`${base}/evidence-bundle?revision=${revision}`,{
        signal:controller.signal,cache:'no-store'
      })
      if(!response.ok){
        const issue=await response.json().catch(()=>null)
        throw Error(typeof issue?.detail==='string'?issue.detail:`Evidence export failed (HTTP ${response.status}).`)
      }
      const name=`experiment-evidence-${id}-r${revision}.zip`
      if(response.headers.get('content-type')!=='application/zip' ||
         response.headers.get('content-disposition')!==`attachment; filename="${name}"`){
        throw Error('Unexpected evidence download. Reload the project and retry.')
      }
      const blob=await response.blob()
      cancelHidden()
      if(controller.signal.aborted || !button.isConnected) return
      const link=document.createElement('a')
      link.href=URL.createObjectURL(blob)
      link.download=name
      link.click()
      setTimeout(()=>URL.revokeObjectURL(link.href),30000)
      setStatus(`Evidence download started for revision ${revision}.`)
    } catch(err){
      if(controller.signal.aborted) return
      setStatus('')
      setError(err.message)
    } finally {
      document.removeEventListener('toggle',cancelHidden,true)
    }
  }

  return <div>
    <h3>Portable evidence · revision {revision}</h3>
    <p>Includes this snapshot, its reported data and all verification attempts for this revision at export time.
      Later exports may include new attempts. No dataset or model files are included.</p>
    {!report.imported_at ? <p>No result was imported when this revision was saved.</p> :
      report.metrics ? <Fields values={report.metrics}/> : <p>This revision did not capture reported metrics.</p>}
    {report.artifacts?.length>0 && <p>Unverified means no attempt was recorded. Unavailable means a check could not finish.
      Only a completed comparison can report a mismatch.</p>}
    <button type="button" disabled={status==='Preparing evidence…'} onClick={download}>Download evidence bundle</button>
    <div role="status">{status}</div>
    {error && <p role="alert">{error}</p>}
  </div>
}

function Snapshot({value,base}){
  const {local,split,specification:spec,declared,reported_result:reported,completeness}=value
  return <>
    <p>Revision {value.revision} · {value.status} · {new Date(value.created_at).toLocaleString()}</p>
    <a download href={`${base}/manifest?revision=${value.revision}&download=true`}>Export manifest JSON</a>
    <h3>Computed locally · SHA-256</h3>
    <Fields values={{
      Dataset:<code>{local.dataset_sha256}</code>,
      Split:<code>{local.split_sha256}</code>,
      Configuration:<code>{local.configuration_sha256}</code>,
      ...Object.fromEntries(Object.entries(local.partitions).map(([part,entry])=>[
        `${part} (${entry.count})`,entry.sha256?<code>{entry.sha256}</code>:'Empty'
      ]))
    }}/>
    <h3>Registered settings</h3>
    <Fields values={{model:spec.model_name,code_version:spec.code_version,training_seed:spec.seed,
      split_seed:split.seed,...spec.training_parameters}}/>
    <h3>Declared metadata and external reports</h3>
    <p>Execution and source revision are unverified. Artifact checks are recorded separately below.</p>
    <Fields values={Object.fromEntries(Object.entries({...declared,...reported.environment}).map(([key,v])=>
      [key,v==null?'Missing':typeof v==='object'?JSON.stringify(v):v]))}/>
    <p>{completeness.missing.length?`Missing fields: ${completeness.missing.join(', ')}`:
      'All tracked fields are present. Reproduction has not been tested.'}</p>
    <EvidenceDownload key={`export-${base}/${value.revision}`} base={base} manifest={value}/>
    {reported.artifacts?.length
      ? <ArtifactIntegrity key={`${base}/${value.revision}`} base={base} manifest={value}/>
      : <p>No artifacts declared in this revision.</p>}
  </>
}

function Reproducibility({base,initial}){
  const url=`${base}/manifest`
  const [latest,setLatest]=useState(initial)
  const [shown,setShown]=useState(initial)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [notice,setNotice]=useState('')

  async function load(revision){
    setError('')
    setNotice('')
    setBusy(true)
    try {
      const response=await fetch(`${url}?revision=${revision}`)
      if(!response.ok) throw Error('Could not retrieve this revision.')
      const snapshot=await response.json()
      if(snapshot.revision!==revision ||
         base!==`/api/projects/${snapshot.project_id}/experiments/${snapshot.experiment_id}`){
        throw Error('Unexpected manifest identity. Reload the project and retry.')
      }
      setShown(snapshot)
    } catch(err){setError(err.message)} finally {setBusy(false)}
  }

  async function save(event){
    event.preventDefault()
    setError('')
    setNotice('')
    setBusy(true)
    try {
      const fields=new FormData(event.currentTarget)
      const metadata=[]
      for(const [key,value] of fields){
        if(!value.trim()) continue
        let encoded=JSON.stringify(value.trim())
        if(['dependencies','model_configuration'].includes(key)){
          // Check syntax but preserve duplicate keys and numeric literals for API validation.
          JSON.parse(value)
          encoded=value
        }
        metadata.push(`${JSON.stringify(key)}:${encoded}`)
      }
      const saved=await postJSON(url,`{${metadata.join(',')}}`)
      setShown(saved)
      setLatest(saved)
      setNotice(`Saved immutable revision ${saved.revision}.`)
    } catch(err){
      setError(err instanceof SyntaxError?'Check the JSON in dependencies and model configuration.':err.message)
    } finally {setBusy(false)}
  }

  return <details>
    <summary>Reproducibility · {latest?`Revision ${latest.revision}`:'No manifest yet'}</summary>
    {shown && <>
      {latest.revision>1 && <div className="experiment-actions">
        <button disabled={busy||shown.revision===1} onClick={()=>load(shown.revision-1)}>Previous revision</button>
        <button disabled={busy||shown.revision===latest.revision} onClick={()=>load(shown.revision+1)}>Next revision</button>
      </div>}
      <Snapshot value={shown} base={base}/>
    </>}
    <form hidden={shown?.revision!==latest?.revision} onSubmit={save} key={latest?.revision}>
      <p>Save the current registry state as a permanent snapshot. Optional declarations are stored and exported.
        Leave unknown values blank and omit secrets.</p>
      <div className="split-settings">
        {Object.entries(declarationLabels).map(([key,label])=>
          <label key={key}>{label}
            <input name={key} defaultValue={latest?.declared[key]??''}/>
          </label>)}
      </div>
      {['dependencies','model_configuration'].map(key=><label key={key}>
        {key==='dependencies'?'Dependencies':'Model configuration'} (JSON object)
        <textarea name={key} rows={2} defaultValue={latest?.declared[key]?JSON.stringify(latest.declared[key]):''}
          placeholder={key==='dependencies'?'{"package":"1.2.3"}':'{"width":64}'}/>
      </label>)}
      <button disabled={busy}>{latest?'Save new revision':'Create manifest'}</button>
    </form>
    <div role="status">{busy?'Processing manifest…':notice}</div>
    {error && <p role="alert">{error}</p>}
  </details>
}

function Experiment({item,projectId,update,latest}){
  const [busy,setBusy]=useState('')
  const [error,setError]=useState('')
  const [notice,setNotice]=useState('')
  const {specification:spec,status,history,result}=item
  const base=`/api/projects/${projectId}/experiments/${spec.experiment_id}`
  const next={proposed:['running','failed'],running:['completed','failed']}[status] || []

  async function submit(action,data){
    setBusy(action)
    setError('')
    setNotice('')
    try {
      if(action==='bundle'){
        const response=await fetch(`${base}/bundle`)
        if(!response.ok){
          const issue=await response.json().catch(()=>null)
          throw Error(issue?.detail || 'Bundle download failed. Reload and try again.')
        }
        const link=document.createElement('a')
        link.href=URL.createObjectURL(await response.blob())
        link.download=`experiment-${spec.experiment_id}.zip`
        link.click()
        setTimeout(()=>URL.revokeObjectURL(link.href),30000)
        setNotice('Experiment bundle download started.')
        return
      }
      if(action==='result'){
        if(data.size>65536) throw Error('Choose a result JSON up to 64 KiB.')
        data=JSON.parse(await data.text())
      }
      update(await post(`${base}/${action}`,data))
      setNotice(action==='status'?`Marked ${data.status}.`:'Result imported. Status unchanged.')
    } catch(err) {
      setError(err instanceof SyntaxError?'Invalid JSON file. Check the result format.':err.message)
    } finally {setBusy('')}
  }

  return <details open={latest}>
    <summary>{spec.model_name} · Split #{spec.split_id} · {status}</summary>
    <h3>{spec.objective}</h3>
    <dl className="constraints">
      <dt>Experiment ID</dt><dd>{spec.experiment_id}</dd>
      <dt>Task</dt><dd>{spec.task_type}</dd>
      <dt>Dataset SHA-256</dt><dd><code>{spec.dataset_sha256}</code></dd>
      <dt>Code version</dt><dd>{spec.code_version}</dd>
      <dt>Training seed</dt><dd>{spec.seed}</dd>
    </dl>
    <h3>Training parameters</h3>
    <Fields values={spec.training_parameters}/>
    <div className="experiment-actions">
      <a download href={`${base}/specification`}>Download specification</a>
      <a download href={`/api/projects/${projectId}/splits/${spec.split_id}/export`}>Download split ZIP</a>
    </div>
    <h3>Status history</h3>
    <ol>{history.map(entry=><li key={entry.status}>{entry.status} · <time dateTime={entry.at}>{new Date(entry.at).toLocaleString()}</time></li>)}</ol>
    <div className="experiment-actions">
      {next.map(value=><button type="button" key={value} disabled={!!busy}
        onClick={()=>submit('status',{status:value})}>Mark {value}</button>)}
    </div>
    {result ? <>
      <h3>Imported result</h3>
      <time dateTime={item.imported_at}>{new Date(item.imported_at).toLocaleString()}</time>
      <p>Metrics, environment and hashes are notebook declarations. See Reproducibility for separate checksum checks.</p>
      <h3>Reported metrics</h3>
      <Fields values={result.metrics}/>
      <h3>Environment</h3>
      <Fields values={result.environment}/>
      <h3>Artifacts</h3>
      <ul>{result.artifacts.map(artifact=><li key={artifact.name}>
        <strong>{artifact.name}</strong> · SHA-256 <code>{artifact.sha256}</code>
      </li>)}</ul>
      {status==='completed' && <button type="button" disabled={!!busy} onClick={()=>submit('bundle')}>
        {busy==='bundle'?'Preparing bundle…':'Download Experiment Bundle'}
      </button>}
    </> : <form onSubmit={event=>{
      event.preventDefault()
      submit('result',new FormData(event.currentTarget).get('result'))
    }}>
      <label>Notebook result JSON<input name="result" type="file" accept=".json,application/json" required disabled={!!busy}/></label>
      <p>Import once. This saves the result without changing status.</p>
      <button disabled={!!busy}>Import result</button>
    </form>}
    {(!result || status!=='completed') && status!=='failed' &&
      <p>Bundle available after completion and result import.</p>}
    <Reproducibility key={base} base={base} initial={item.manifest}/>
    <div role="status">{busy ? (busy==='bundle'?'Preparing ZIP…':'Saving…') : notice}</div>
    {error && <p role="alert">{error}</p>}
  </details>
}

export default function Experiments({projectId,splits}){
  const url=`/api/projects/${projectId}/experiments`
  const [splitId,setSplitId]=useState('')
  const selected=splits.find(s=>String(s.id)===splitId)??splits[0]
  const [items,setItems]=useState(null)
  const [registered,setRegistered]=useState('')
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  useEffect(()=>{
    const controller=new AbortController()
    fetch(`${url}?include_manifest=true`,{signal:controller.signal}).then(response=>{
      if(!response.ok) throw Error()
      return response.json()
    }).then(setItems).catch(()=>{
      if(!controller.signal.aborted) setError('Could not load experiments. Reload to try again.')
    })
    return ()=>controller.abort()
  },[url])

  async function create(event){
    event.preventDefault()
    const form=event.currentTarget
    const data=Object.fromEntries(new FormData(form))
    setRegistered('')
    setBusy(true)
    setError('')
    try {
      const saved=await post(url,{
        split_id:Number(data.split_id),seed:Number(data.seed),objective:data.objective,
        model_name:data.model_name,code_version:data.code_version,
        training_parameters:{epochs:Number(data.epochs),batch_size:Number(data.batch_size),
          learning_rate:Number(data.learning_rate),optimizer:data.optimizer,
          ...(data.image_size?{image_size:Number(data.image_size)}:{})}
      })
      setItems(previous=>[saved,...previous])
      setRegistered(`Registered ${saved.specification.model_name} as proposed.`)
      form.reset()
      setSplitId('')
    } catch(err){setError(err.message)} finally {setBusy(false)}
  }

  function update(saved){
    setItems(previous=>previous.map(item=>item.specification.experiment_id===saved.specification.experiment_id?saved:item))
  }

  return <div className="plans experiments">
    <h2>Experiments</h2>
    <p>Register a run for a saved split. Training and status updates are manual.</p>
    <form onSubmit={create}>
      <label>Dataset split<select name="split_id" required value={selected?.id??''} onChange={e=>setSplitId(e.target.value)}>
        {splits.map(s=><option value={s.id} key={s.id}>#{s.id} · {s.dataset_type} · {s.source_sha256.slice(0,12)} · Split seed {s.seed}</option>)}
      </select></label>
      <label>Objective<textarea name="objective" maxLength={500} required rows={2}/></label>
      <div className="split-settings">
        <label>Model name<input name="model_name" required maxLength={120}/></label>
        <label>Code version<input name="code_version" required maxLength={120} placeholder="Commit or notebook version"/></label>
        <label>Training seed<input name="seed" type="number" min="0" max="4294967295" required defaultValue={42}/></label>
      </div>
      <div className="split-settings">
        <label>Epochs<input name="epochs" type="number" min="1" required/></label>
        <label>Batch size<input name="batch_size" type="number" min="1" required/></label>
        {selected?.dataset_type==='detection'&&
          <label>Image size (px)<input name="image_size" type="number" min="64" max="1280" step="32" required defaultValue={640}/></label>}
        <label>Learning rate<input name="learning_rate" type="number" min="0" step="any" required/></label>
        <label>Optimizer<input name="optimizer" required maxLength={120}/></label>
      </div>
      <button disabled={!items||busy}>{busy?'Saving…':'Register experiment'}</button>
      {error && <p role="alert">{error}</p>}
    </form>
    {!items && !error && <p>Loading experiments…</p>}
    {items?.length===0 && <p className="hint">No experiments registered for this project.</p>}
    <div role="status">{registered}</div>
    {items?.map((item,i)=><Experiment key={item.specification.experiment_id} item={item} projectId={projectId} update={update} latest={i===0}/>)}
  </div>
}
