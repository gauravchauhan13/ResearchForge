import {useEffect, useState} from 'react'
import DatasetSplits from './DatasetSplits'

function DetectionCounts({dataset}){
  return <>
    <p>{dataset.image_count} images · {dataset.box_count} boxes · {dataset.empty_labels} images without objects</p>
    <p>{dataset.missing_labels} missing labels · {dataset.invalid_labels} invalid labels · {dataset.unmatched_labels} labels without images</p>
    <table>
      <thead><tr><th scope="col">Class</th><th scope="col">ID</th><th scope="col">Boxes</th></tr></thead>
      <tbody>
        {dataset.class_names.map((name,id)=>
          <tr key={name}><th scope="row">{name}</th><td>{id}</td><td>{dataset.class_distribution[name]}</td></tr>
        )}
      </tbody>
    </table>
  </>
}

function DatasetSummary({dataset,latest}){
  const detection=dataset.dataset_type==='detection'
  return <details open={latest}>
    <summary>{dataset.filename || 'Unsaved inspection'} · {detection?'YOLO detection':'Classification'} · {dataset.class_count} {dataset.class_count===1?'class':'classes'} · {dataset.valid_images} valid images</summary>
    <p>Version <code title={dataset.version}>{dataset.version.slice(0,12)}</code></p>
    <p>{dataset.corrupt_images} corrupt · {dataset.duplicate_images} duplicate copies among valid images</p>
    {detection ? <DetectionCounts dataset={dataset}/> : <table>
      <thead><tr><th scope="col">Class</th><th scope="col">Valid</th><th scope="col">Corrupt</th></tr></thead>
      <tbody>
        {Object.entries(dataset.class_distribution).map(([label,counts])=>
          <tr key={label}><th scope="row">{label}</th><td>{counts.valid}</td><td>{counts.corrupt}</td></tr>
        )}
      </tbody>
    </table>}
  </details>
}

export default function Datasets({projectId}){
  const url=`/api/projects/${projectId}/datasets`
  const [datasets,setDatasets]=useState(null)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [type,setType]=useState('classification')
  const uploadMiB=type==='detection'?12:8
  const [report,setReport]=useState(null)

  useEffect(()=>{
    const controller=new AbortController()
    fetch(url,{signal:controller.signal}).then(response=>{
      if(!response.ok) throw Error()
      return response.json()
    }).then(setDatasets).catch(()=>{
      if(!controller.signal.aborted) setError('Cannot load saved datasets. Reload to try again.')
    })
    return ()=>controller.abort()
  },[url])

  async function inspect(event){
    event.preventDefault()
    const form=event.currentTarget
    const body=new FormData(form)
    setReport(null)
    const file=body.get('file')
    if(!file.size) return setError('The ZIP file is empty.')
    if(file.size>uploadMiB*1024*1024) return setError(`Choose a ZIP up to ${uploadMiB} MiB.`)
    setBusy(true)
    setError('')
    try {
      const response=await fetch(url,{method:'POST',body})
      const result=await response.json()
      if(!response.ok){
        if(result.detail?.summary){
          setReport(result.detail)
          return setError(result.detail.message)
        }
        return setError(typeof result.detail==='string'?result.detail:'Choose one valid dataset ZIP.')
      }
      setDatasets(previous=>[result,...previous])
      form.elements.file.value=''
    } catch {
      setError('Could not confirm the inspection. Reload to check saved datasets.')
    } finally {setBusy(false)}
  }

  return <>
  <form className="datasets" onSubmit={inspect}>
    <h2>Image datasets</h2>
    <label>Dataset type
      <select name="dataset_type" value={type} disabled={busy} onChange={event=>{
        setType(event.target.value)
        setError('')
        setReport(null)
      }}>
        <option value="classification">Image classification</option>
        <option value="detection">Object detection (YOLO)</option>
      </select>
    </label>
    {type==='detection'
      ? <p>Include <code>classes.txt</code> and pairs like <code>images/road.jpg</code> and <code>labels/road.txt</code>. Use an empty label file for an image with no objects.</p>
      : <p>Use one folder per class, such as <code>cats/01.jpg</code> and <code>dogs/02.png</code>.</p>}
    <label>Dataset ZIP ({uploadMiB} MiB uploaded, 32 MiB expanded)
      <input type="file" name="file" accept=".zip,application/zip" required disabled={busy}/>
    </label>
    <button disabled={!datasets||busy}>{busy?'Inspecting images…':'Inspect and save dataset'}</button>
    {error && <p role="alert">{error}</p>}
    {report && <>
      <ul>{report.errors.map(message=><li key={message}>{message}</li>)}</ul>
      <DatasetSummary dataset={report.summary} latest/>
    </>}
    <div aria-live="polite">
      {!datasets && !error && <p>Loading datasets…</p>}
    {datasets?.length===0 && <p className="hint">No datasets yet. Inspect a ZIP to create splits and register experiments.</p>}
      {datasets?.map((dataset,i)=><DatasetSummary key={dataset.id} dataset={dataset} latest={i===0}/>)}
    </div>
  </form>
  {datasets?.length>0 && <DatasetSplits projectId={projectId} datasets={datasets}/>}
  </>
}
