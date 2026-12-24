'use client'
import Link from 'next/link'
import ProjectConstraints from './ProjectConstraints'
import {useEffect,useState} from 'react'

export default function Workspace(){
  const [projects,setProjects]=useState(null)
  const [error,setError]=useState('')
  const [saving,setSaving]=useState(false)

  useEffect(()=>{
    fetch('/api/projects').then(response=>{
      if(!response.ok) throw Error()
      return response.json()
    }).then(setProjects).catch(()=>setError('Cannot load projects. Check the API and reload.'))
  },[])

  async function save(event){
    event.preventDefault()
    const form=event.currentTarget
    setSaving(true)
    setError('')
    try {
      const data=Object.fromEntries(new FormData(form))
      for(const field of ['max_latency_ms','max_model_size_mb']){
        if(data[field]===''){
          data[field]=null
          continue
        }
        data[field]=Number(data[field])
        if(!Number.isFinite(data[field]) || data[field]<=0){
          return setError('Enter limits greater than zero or leave them blank.')
        }
      }
      const response=await fetch('/api/projects',{
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify(data)
      })
      if(response.status===422) return setError('Enter a name, goal and target device. Any limits must be greater than zero.')
      if(!response.ok) throw Error()
      const project=await response.json()
      setProjects(previous=>[project,...previous])
      form.reset()
    } catch {
      setError('Save could not be confirmed. Reload to check your projects.')
    } finally {setSaving(false)}
  }

  return <main>
    <small className="eyebrow">Workspace</small>
    <h1>Projects</h1>
    <p className="lead">Open a saved project or start with a goal and device constraints.</p>
    <section className="workspace">
      <form onSubmit={save}>
        <h2>New project</h2>
        <label>Project name<input name="name" required maxLength={100} placeholder="RoadGuard"/></label>
        <label>Research goal<textarea name="goal" required maxLength={1000} rows={5} placeholder="Detect road damage on a phone in under 50 ms per image."/></label>
        <label>Target device<input name="target_device" required maxLength={100} placeholder="Google Pixel 8"/></label>
        <div className="limits">
          <label>Max latency (ms)<input name="max_latency_ms" type="number" min="0" step="any" placeholder="Optional"/></label>
          <label>Max model size (MB)<input name="max_model_size_mb" type="number" min="0" step="any" placeholder="Optional"/></label>
        </div>
        <button disabled={!projects||saving}>{saving?'Saving…':'Create project →'}</button>
        {projects && error && <p role="alert">{error}</p>}
      </form>
      <div aria-live="polite">
        <h2>Saved projects {projects && <span className="count">{projects.length}</span>}</h2>
        {!projects && (error ? <p role="alert">{error} <a href="/">Try again</a></p> : <p role="status">Loading projects…</p>)}
        {projects?.length===0 && <div className="empty"><h3>No saved projects yet</h3><p>Create a project to upload papers, inspect datasets and track experiments.</p></div>}
        {projects?.map(p=>
          <Link className="project-card" key={p.id} href={`/projects/${p.id}`}>
            <article>
              <small>Project #{p.id}</small><span className="arrow" aria-hidden="true">↗</span><h3>{p.name}</h3>{p.goal}
              <ProjectConstraints project={p}/>
            </article>
          </Link>
        )}
      </div>
    </section>
  </main>
}
