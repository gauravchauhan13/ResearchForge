import {useEffect, useState} from 'react'
import Experiments from './Experiments'

const parts=['train','validation','test']

function SplitSummary({split,filename,url,latest}){
  const detection=split.dataset_type==='detection'
  return <details open={latest}>
    <summary>Split #{split.id} · {filename} · {split.source_sha256.slice(0,12)} · Seed {split.seed} ({split.algorithm})</summary>
    <p>{parts.map(part=>`${part} ${split.proportions[part]}`).join(' · ')}</p>
    <p>{detection?'Counts show images / boxes. An image can contain multiple classes.':'Counts show valid images.'}</p>
    <table>
      <thead><tr><th>Class</th><th>Train</th><th>Validation</th><th>Test</th></tr></thead>
      <tbody>
        {split.classes.map(name=><tr key={name}>
          <th scope="row">{name}</th>
          {parts.map(part=>{
            const counts=split.summary[part]
            return <td key={part}>{counts.class_images[name]}{detection && ` / ${counts.class_boxes[name]}`}</td>
          })}
        </tr>)}
      </tbody>
      <tfoot><tr><th scope="row">Total</th>{parts.map(part=>
        <td key={part}>{split.summary[part].images}{detection && ` / ${split.summary[part].boxes}`}</td>
      )}</tr></tfoot>
    </table>
    {split.warnings.length>0 && <ul>{split.warnings.map(w=><li key={w}>{w}</li>)}</ul>}
    <a href={`${url}/${split.id}/export`} download>Download split ZIP</a>
  </details>
}

export default function DatasetSplits({projectId,datasets}){
  const url=`/api/projects/${projectId}/splits`
  const [splits,setSplits]=useState(null)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  useEffect(()=>{
    const controller=new AbortController()
    fetch(url,{signal:controller.signal}).then(response=>{
      if(!response.ok) throw Error()
      return response.json()
    }).then(setSplits).catch(()=>{
      if(!controller.signal.aborted) setError('Could not load saved splits. Reload to try again.')
    })
    return ()=>controller.abort()
  },[url])

  async function save(event){
    event.preventDefault()
    const data=Object.fromEntries(new FormData(event.currentTarget))
    for(const field of ['seed',...parts]) data[field]=Number(data[field])
    if(!Number.isSafeInteger(data.seed)) return setError('Use a whole number within the safe integer range for the seed.')
    if(Math.abs(data.train+data.validation+data.test-1)>1e-12) return setError('The three proportions must sum to 1.')
    await submit(url,{headers:{'Content-Type':'application/json'},body:JSON.stringify(data)})
  }

  async function submit(endpoint,options){
    setError('')
    setBusy(true)
    try {
      const response=await fetch(endpoint,{method:'POST',...options})
      const result=await response.json()
      if(!response.ok) return setError(typeof result.detail==='string'?result.detail:'Check your dataset and split settings.')
      setSplits(previous=>[result,...previous.filter(item=>item.id!==result.id)])
    } catch {
      setError('Could not confirm the split. Reload to check saved splits.')
    } finally {setBusy(false)}
  }

  return <>
  <form className="datasets splits" onSubmit={save}>
    <h2>Dataset splits</h2>
    <label>Dataset version
      <select name="version">
        {datasets.map(d=><option key={d.version} value={d.version}>{d.filename} · {d.dataset_type} · {d.version.slice(0,12)}</option>)}
      </select>
    </label>
    <p>Enter proportions that sum to 1. Exact copies stay together, so actual counts may vary.</p>
    <div className="split-settings">
      <label>Seed<input type="number" name="seed" defaultValue={42} required/></label>
      {parts.map(part=><label key={part}>{part[0].toUpperCase()+part.slice(1)}
        <input type="number" name={part} min="0" max="1" step="any" defaultValue={part==='train'?0.8:0.1} required/>
      </label>)}
    </div>
    <button disabled={!splits||busy}>{busy?'Splitting…':'Create split'}</button>
  </form>
  <form className="datasets splits" onSubmit={event=>{
    event.preventDefault()
    submit(url+'/import',{body:new FormData(event.currentTarget)})
  }}>
    <h3>Import fixed assignments (v1)</h3>
    <p>The dataset is matched by its SHA-256 in this project. Import preserves the supplied partitions.</p>
    <label>Assignment manifest<input type="file" name="manifest" accept=".json" required/></label>
    <label>Fingerprint freeze<input type="file" name="freeze" accept=".json" required/></label>
    <button disabled={!splits||busy}>Import fixed split</button>
    {error && <p role="alert">{error}</p>}
    <div aria-live="polite">
      {!splits && !error && <p role="status">Loading splits…</p>}
      {splits?.length===0 && <p className="hint">Create or import a split to register an experiment.</p>}
      {splits?.map((split,i)=><SplitSummary key={split.id} split={split} url={url} latest={i===0}
        filename={datasets.find(d=>d.version===split.source_sha256)?.filename}/>)}
    </div>
  </form>
  {splits?.length>0 && <Experiments projectId={projectId} splits={splits}/>}
  </>
}
