import {useEffect, useState} from 'react'

function DatasetSummary({dataset,latest}){
  return <details open={latest}>
    <summary>{dataset.filename} · {dataset.class_count} {dataset.class_count===1?'class':'classes'} · {dataset.valid_images} valid images</summary>
    <p>Version <code title={dataset.version}>{dataset.version.slice(0,12)}</code></p>
    <p>{dataset.corrupt_images} corrupt · {dataset.duplicate_images} duplicate copies among valid images</p>
    <table>
      <thead><tr><th scope="col">Class</th><th scope="col">Valid</th><th scope="col">Corrupt</th></tr></thead>
      <tbody>
        {Object.entries(dataset.class_distribution).map(([label,counts])=>
          <tr key={label}><th scope="row">{label}</th><td>{counts.valid}</td><td>{counts.corrupt}</td></tr>
        )}
      </tbody>
    </table>
  </details>
}

export default function Datasets({projectId}){
  const url=`/api/projects/${projectId}/datasets`
  const [datasets,setDatasets]=useState(null)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')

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
    const file=body.get('file')
    if(!file.size) return setError('The ZIP file is empty.')
    if(file.size>8*1024*1024) return setError('Choose a ZIP up to 8 MiB.')
    setBusy(true)
    setError('')
    try {
      const response=await fetch(url,{method:'POST',body})
      const result=await response.json()
      if(!response.ok){
        return setError(typeof result.detail==='string'?result.detail:'Choose one valid dataset ZIP.')
      }
      setDatasets(previous=>[result,...previous])
      form.reset()
    } catch {
      setError('Could not confirm the inspection. Reload to check saved datasets.')
    } finally {setBusy(false)}
  }

  return <form className="datasets" onSubmit={inspect}>
    <h2>Image datasets</h2>
    <p>Use one folder per class, such as <code>cats/01.jpg</code> and <code>dogs/02.png</code>. The original ZIP stays on this computer.</p>
    <label>Dataset ZIP (8 MiB uploaded, 32 MiB expanded)
      <input type="file" name="file" accept=".zip,application/zip" required disabled={busy}/>
    </label>
    <button disabled={!datasets||busy}>{busy?'Inspecting images…':'Inspect and save dataset'}</button>
    {error && <p role="alert">{error}</p>}
    <div aria-live="polite">
      {!datasets && !error && <p>Loading datasets…</p>}
      {datasets?.map((dataset,i)=><DatasetSummary key={dataset.id} dataset={dataset} latest={i===0}/>)}
    </div>
  </form>
}
