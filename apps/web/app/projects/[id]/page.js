'use client'
import Link from 'next/link'
import ProjectConstraints from '../../ProjectConstraints'
import Documents from './Documents'
import Datasets from './Datasets'
import ResearchAnswers from './ResearchAnswers'
import ResearchPlans from './ResearchPlans'
import {use, useEffect, useState} from 'react'

export default function ProjectPage({params}){
  const {id}=use(params)
  const [project,setProject]=useState(null)
  const [error,setError]=useState('')

  useEffect(()=>{
    const controller=new AbortController()
    setProject(null)
    setError('')
    fetch(`/api/projects/${encodeURIComponent(id)}`,{signal:controller.signal})
      .then(async response=>{
        if(response.status===404 || response.status===422){
          setError('Project not found. Check the link or choose another saved project.')
          return
        }
        if(!response.ok) throw Error()
        setProject(await response.json())
      })
      .catch(()=>{
        if(!controller.signal.aborted) setError('Cannot load this project. Check the API and reload.')
      })
    return ()=>controller.abort()
  },[id])

  return <main className="project-detail">
    <header><b>◈ ResearchForge</b><Link href="/">← Back to Projects</Link></header>
    {error ? <p role="alert">{error}</p> : project ? <>
      <h1>{project.name}</h1>
      <article>
        <h2>Research goal</h2>{project.goal}
        <ProjectConstraints project={project}/>
      </article>
      <Datasets key={`datasets-${project.id}`} projectId={project.id}/>
      <ResearchPlans key={`plans-${project.id}`} projectId={project.id}/>
      <ResearchAnswers key={`answers-${project.id}`} projectId={project.id}/>
      <Documents key={project.id} projectId={project.id}/>
    </> : <p role="status">Loading project…</p>}
  </main>
}
