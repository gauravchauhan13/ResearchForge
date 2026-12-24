import {useEffect, useState} from 'react'

const outcomes={
  unverified:'Unverified',matched:'Checksum matched',mismatch:'Checksum mismatch',
  unavailable:'Unavailable',missing_checksum:'Missing declared checksum'
}

class VerificationError extends Error {}

function failure(status){
  const message={
    408:'Upload timed out. Check history before retrying.',
    409:'The declaration or evidence changed. Reload the project.',
    413:'Choose a file up to 8 MiB.',
    429:'All verification slots are busy. Retry shortly.',
    503:'Verification service busy. Retry shortly.'
  }[status]
  return new VerificationError(`HTTP ${status} · ${message||'Could not confirm verification. Check the history before retrying.'}`)
}

function sameDeclaration(item,declared){
  return declared && item.name===declared.name && item.declared_sha256===(declared.sha256??null) &&
    item.declared_size_bytes===(declared.size_bytes??null)
}

function belongsTo(entry,manifest){
  return entry.project_id===manifest.project_id && entry.experiment_id===manifest.experiment_id &&
    entry.manifest_revision===manifest.revision &&
    sameDeclaration(entry,manifest.reported_result.artifacts[entry.artifact_index])
}

async function read(url,manifest,signal){
  const response=await fetch(url,{signal,cache:'no-store'})
  if(!response.ok) throw failure(response.status)
  const value=await response.json()
  const declarations=manifest.reported_result.artifacts
  if(value.manifest_revision!==manifest.revision || !value.history.every(entry=>belongsTo(entry,manifest)) ||
    value.summary.length!==declarations.length) throw failure(409)
  value.summary.forEach((item,i)=>{
    const latest=value.history.find(entry=>entry.artifact_index===i)
    if(item.artifact_index!==i || !sameDeclaration(item,declarations[i]) ||
      item.latest_verification_id!==(latest?.verification_id??null) ||
      (latest && latest.outcome!==item.outcome)) throw failure(409)
  })
  return value
}

export default function ArtifactIntegrity({base,manifest}){
  const revision=manifest.revision
  const url=`${base}/verifications?revision=${revision}`
  const [data,setData]=useState(null)
  const [busy,setBusy]=useState(false)
  const [notice,setNotice]=useState('')
  const [error,setError]=useState('')
  const [refresh,setRefresh]=useState(0)

  useEffect(()=>{
    const controller=new AbortController()
    setBusy(true)
    read(url,manifest,controller.signal).then(value=>{
      if(!controller.signal.aborted) setData(value)
    }).catch(err=>{
      if(!controller.signal.aborted){
        setData(null)
        setError(err instanceof VerificationError?err.message:'Could not load verification history. Refresh before retrying.')
      }
    }).finally(()=>{if(!controller.signal.aborted) setBusy(false)})
    return ()=>controller.abort()
  },[url,manifest,refresh])

  async function verify(event,item){
    event.preventDefault()
    const form=event.currentTarget
    const file=form.elements.artifact.files[0]
    setNotice('')
    setError('')
    if(!file?.size) return setError('Choose a nonempty artifact file.')
    if(file.size>8*1024*1024) return setError('Choose a file up to 8 MiB.')
    setBusy(true)
    try {
      const response=await fetch(`${url}&artifact_index=${item.artifact_index}`,{
        method:'POST',body:file,headers:{'Content-Type':'application/octet-stream','X-Artifact-Size':String(file.size)}
      })
      if(!response.ok) throw failure(response.status)
      const value=await response.json()
      if(!belongsTo(value,manifest)||value.artifact_index!==item.artifact_index) throw failure(409)
      setNotice(`${item.name} · ${outcomes[value.outcome]}`)
      form.reset()
    } catch(err) {
      setError(err instanceof VerificationError?err.message:'Could not confirm the upload. Check the history before retrying.')
    } finally {
      setRefresh(n=>n+1)
    }
  }

  return <div>
    <h3>Artifact integrity · revision {revision}</h3>
    <p>Select the local file for each declaration. Only the checksum and attempt details are saved.
      A match establishes byte agreement only. It does not establish authenticity, safety or training correctness.</p>
    <div role="status">{busy?'Processing verification data…':notice}</div>
    {error && <p role="alert">{error}</p>}
    {data?.summary.map(item=>{
      const last=data.history.find(entry=>entry.verification_id===item.latest_verification_id)
      return <form key={item.artifact_index} onSubmit={e=>verify(e,item)}>
        <strong>{item.name} · {outcomes[item.outcome]}</strong>
        <p>Declared SHA-256 <code>{item.declared_sha256??'Missing'}</code></p>
        {last && <p>Last computed SHA-256 <code>{last.computed_sha256??'Unavailable'}</code></p>}
        {item.declared_size_bytes!=null && <p>Declared size {item.declared_size_bytes} bytes</p>}
        {last && item.declared_size_bytes!=null && last.observed_size_bytes!==item.declared_size_bytes &&
          <p role="alert">Size differs from the declaration. Observed {last.observed_size_bytes} bytes.</p>}
        <label>Local file for {item.name} (8 MiB maximum)
          <input type="file" name="artifact" required disabled={busy}/>
        </label>
        <button disabled={busy}>Check checksum for {item.name}</button>
      </form>
    })}
    <h3>Verification history</h3>
    <div className="experiment-actions">
      <button disabled={busy} type="button" onClick={()=>{setError('');setNotice('');setRefresh(n=>n+1)}}>Refresh history</button>
      {!!data?.history.length && <a download href={`${url}&download=true`}>Export history JSON</a>}
    </div>
    {data?.history.length===0 && <p>No attempts for this revision.</p>}
    {data?.history.map(entry=><details key={entry.verification_id}>
      <summary>#{entry.verification_id} · {entry.name} · {outcomes[entry.outcome]} · {new Date(entry.verified_at).toLocaleString()}</summary>
      <p>Declared SHA-256 <code>{entry.declared_sha256??'Missing'}</code></p>
      <p>Computed SHA-256 <code>{entry.computed_sha256??'Unavailable'}</code></p>
      <p>Observed {entry.observed_size_bytes} bytes</p>
      {entry.declared_size_bytes!=null && entry.declared_size_bytes!==entry.observed_size_bytes &&
        <p>Observed size differs from the declaration.</p>}
      {entry.failure && <p>{entry.failure}</p>}
      <a download href={`${url}&verification_id=${entry.verification_id}&download=true`}>Export evidence JSON</a>
    </details>)}
  </div>
}
