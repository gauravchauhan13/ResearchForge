import {useEffect, useState} from 'react'
import ProjectConstraints from '../../ProjectConstraints'

const statuses={
  approved:'Passed citation and constraint checks',
  needs_review:'Review failed after one revision',
  unconfigured:'Provider not configured',
  insufficient_evidence:'Insufficient evidence',
  provider_error:'Provider error',
  retrieval_error:'Retrieval error'
}

function PlanRun({run,latest}){
  const {request,plan,evidence,status,trace}=run
  return <details open={latest}>
    <summary>Plan #{run.id} · {statuses[status]}</summary>
    <p>{request.goal}</p>
    <ProjectConstraints project={request}/>
    {plan && status==='approved' && <>
      <h3>Proposed comparison</h3>
      <ol>
        <li>Compare {plan.baseline} with {plan.candidate} using {plan.validation} validation and the same data splits.</li>
        <li>Evaluate both models on {plan.metric}.</li>
        <li>Measure inference latency on {plan.target_device} and exported model size. Exclude models that exceed any stated limit.</li>
      </ol>
      <h3>Supporting passages</h3>
      {plan.claims.map(({quote,source},i)=>
        <blockquote key={i}>“{quote}” <cite>{evidence[source-1].source_label}</cite></blockquote>
      )}
    </>}
    {plan && status!=='approved' && <p>Unapproved draft for {plan.baseline} and {plan.candidate}. Its claims are withheld.</p>}
    <h3>Step trace</h3>
    <ol>{trace.map((line,i)=><li key={i}>{line}</li>)}</ol>
  </details>
}

export default function ResearchPlans({projectId}){
  const url=`/api/projects/${projectId}/research/plans`
  const [runs,setRuns]=useState(null)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')

  useEffect(()=>{
    const controller=new AbortController()
    fetch(url,{signal:controller.signal}).then(response=>{
      if(!response.ok) throw Error()
      return response.json()
    }).then(setRuns).catch(()=>{
      if(!controller.signal.aborted) setError('Could not load saved plans. Reload to try again.')
    })
    return ()=>controller.abort()
  },[url])

  async function createPlan(){
    setBusy(true)
    setError('')
    try {
      const response=await fetch(url,{method:'POST'})
      if(!response.ok) throw Error()
      const run=await response.json()
      setRuns(previous=>[run,...previous])
    } catch {
      setError('Could not confirm the plan. Reload to check saved requests.')
    } finally {setBusy(false)}
  }

  return <div className="plans">
    <h2>Research plan</h2>
    <p>Send the goal, constraints and matching PDF passages to the configured model for a proposed comparison. No training will run.</p>
    <button disabled={!runs||busy} onClick={createPlan}>{busy?'Preparing plan…':'Create research plan'}</button>
    {error && <p role="alert">{error}</p>}
    <div aria-live="polite">
      {!runs && !error && <p>Loading saved plans…</p>}
    {runs?.length===0 && <p className="hint">Your first plan and review steps will appear here.</p>}
      {runs?.map((run,i)=><PlanRun key={run.id} run={run} latest={i===0}/>)}
    </div>
  </div>
}
