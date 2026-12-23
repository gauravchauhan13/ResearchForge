'use client'
import Link from 'next/link'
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
      const response=await fetch('/api/projects',{
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify(Object.fromEntries(new FormData(form)))
      })
      if(response.status===422) return setError('Enter a name and goal with at least one visible character.')
      if(!response.ok) throw Error()
      const project=await response.json()
      setProjects(previous=>[project,...previous])
      form.reset()
    } catch {
      setError('Save could not be confirmed. Reload to check your projects.')
    } finally {setSaving(false)}
  }

  return <main>
    <header><b>◈ ResearchForge</b><small>01 / WORKSPACE</small></header>
    <h1>Projects</h1>
    <section>
      <form onSubmit={save}>
        <h2>New project</h2>
        <label>Project name<input name="name" required maxLength={100} placeholder="RoadGuard"/></label>
        <label>Research goal<textarea name="goal" required maxLength={1000} rows={5} placeholder="Detect road damage on a phone in under 50 ms per image."/></label>
        <button disabled={!projects||saving}>{saving?'Saving…':'Create project →'}</button>
        <p role="alert">{error}</p>
      </form>
      <div aria-live="polite">
        <h2>Saved projects · {projects?.length ?? '…'}</h2>
        {projects?.length===0 && <p>Your first project will appear here.</p>}
        {projects?.map(p=>
          <Link className="project-card" key={p.id} href={`/projects/${p.id}`}>
            <article><small>PROJECT / {p.id} →</small><h3>{p.name}</h3>{p.goal}</article>
          </Link>
        )}
      </div>
    </section>
  </main>
}
