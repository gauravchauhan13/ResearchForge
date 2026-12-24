'use client'

import Link from 'next/link'
import {useEffect,useState} from 'react'

function Brand(){
  return <Link className="brand" href="/">
    <svg width="32" height="32" viewBox="0 0 32 32" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2">
      <path d="M2 10 16 3l14 7-14 7z" fill="currentColor"/>
      <path d="m2 16 14 7 14-7M2 22l14 7 14-7"/>
    </svg>
    ResearchForge
  </Link>
}

export default function Session({children}){
  const [user,setUser]=useState(undefined)
  const [error,setError]=useState('')
  const [offline,setOffline]=useState(false)
  const [busy,setBusy]=useState(false)

  useEffect(()=>{
    const controller=new AbortController()
    let latest=0
    async function refresh(){
      const id=++latest
      try {
        const response=await fetch('/api/auth/session',{cache:'no-store',signal:controller.signal})
        if(id!==latest) return
        if(response.status===401){setOffline(false);setUser(null);return}
        if(!response.ok) throw Error()
        const account=await response.json()
        if(id===latest){setOffline(false);setUser(account.username)}
      } catch {
        if(!controller.signal.aborted && id===latest){
          setUser(previous=>previous??null)
          setOffline(true)
        }
      }
    }
    refresh()
    const timer=setInterval(refresh,60000)
    window.addEventListener('pageshow',refresh)
    window.addEventListener('focus',refresh)
    return ()=>{
      clearInterval(timer)
      controller.abort()
      window.removeEventListener('pageshow',refresh)
      window.removeEventListener('focus',refresh)
    }
  },[])

  async function change(event){
    event.preventDefault()
    setError('')
    setOffline(false)
    setBusy(true)
    try {
      const response=await fetch(user?'/api/auth/logout':'/api/auth/login',{
        method:'POST',headers:{'Content-Type':'application/json'},
        body:user?undefined:JSON.stringify(Object.fromEntries(new FormData(event.currentTarget)))
      })
      if(user && (response.ok || response.status===401)){
        window.location.replace('/')
        return
      }
      if(!response.ok){
        const data=await response.json()
        return setError(data.detail || 'Sign-in failed. Please try again.')
      }
      setUser((await response.json()).username)
    } catch {
      setError('Could not confirm your session. Reload and try again.')
    } finally {setBusy(false)}
  }

  const message=error||(offline?'Cannot reach ResearchForge. Check the connection and retry.':'')
  if(user===undefined) return <main><p role="status">Checking session…</p></main>
  if(!user) return <main className="sign-in">
    <div className="intro">
      <Brand/>
      <p className="headline">From source <br/>to experiment.</p>
      <p>Keep research, datasets and results together in a private project workspace.</p>
    </div>
    <form onSubmit={change}>
      <small>Workspace access</small><h1>Sign in</h1>
      <label>Username<input name="username" autoComplete="username" required maxLength={64}/></label>
      <label>Password<input name="password" type="password" autoComplete="current-password" required maxLength={256}/></label>
      {message && <p role="alert">{message}</p>}
      <button disabled={busy}>{busy?'Signing in…':'Sign in'}</button>
    </form>
  </main>
  return <>
    <header className="masthead"><div className="account">
      <Brand/>
      <span>{user}</span>
      <button disabled={busy} onClick={change}>Sign out</button>
      {message && <span role="alert">{message}</span>}
    </div></header>
    <div key={user}>{children}</div>
  </>
}
