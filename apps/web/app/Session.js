'use client'

import Link from 'next/link'
import {useEffect,useRef,useState} from 'react'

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
  const [signup,setSignup]=useState(false)
  const changing=useRef(false)
  const latest=useRef(0)
  const [busy,setBusy]=useState(false)

  useEffect(()=>{
    const controller=new AbortController()
    async function refresh(){
      if(changing.current) return
      const id=++latest.current
      try {
        const response=await fetch('/api/auth/session',{cache:'no-store',signal:controller.signal})
        if(changing.current || id!==latest.current) return
        if(response.status===401){setOffline(false);setUser(null);return}
        if(!response.ok) throw Error()
        const account=await response.json()
        if(!changing.current && id===latest.current){setOffline(false);setUser(account.username)}
      } catch {
        if(!changing.current && !controller.signal.aborted && id===latest.current){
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
    if(changing.current) return
    const form=user?null:new FormData(event.currentTarget)
    if(signup && form && form.get('password')!==form.get('confirm')){
      return setError('Passwords do not match. Enter the same password twice.')
    }
    latest.current++
    changing.current=true
    setBusy(true)
    try {
      const response=await fetch(user?'/api/auth/logout':signup?'/api/auth/signup':'/api/auth/login',{
        method:'POST',headers:{'Content-Type':'application/json'},
        body:user?undefined:JSON.stringify({username:form.get('username'),password:form.get('password')})
      })
      if(user && (response.ok || response.status===401)){
        window.location.replace('/')
        return
      }
      if(!response.ok){
        const data=await response.json()
        return setError(typeof data.detail==='string'?data.detail:'Please try again.')
      }
      setUser((await response.json()).username)
      setSignup(false)
    } catch {
      setError('Could not confirm your session. Reload and try again.')
    } finally {changing.current=false;setBusy(false)}
  }

  const message=error||(offline?'Cannot reach ResearchForge. Check the connection and retry.':'')
  if(user===undefined) return <main><p role="status">Checking session…</p></main>
  if(!user) return <main className="sign-in">
    <div className="intro">
      <Brand/>
      <p className="headline">From source <br/>to experiment.</p>
      <p>Keep research, datasets and results together in a private project workspace.</p>
    </div>
    <form key={signup?'signup':'login'} onSubmit={change}>
      <small>Workspace access</small>
      <h1>{signup?'Create account':'Sign in'}</h1>
      <label>Username
        {signup && <span className="field-help">Use letters A-Z, numbers, dots, dashes or underscores.</span>}
        <input name="username" autoComplete="username" required maxLength={64}/>
      </label>
      <label>Password
        {signup && <span className="field-help">Use 12 to 256 characters.</span>}
        <input name="password" type="password" autoComplete={signup?'new-password':'current-password'}
          required minLength={signup?12:undefined} maxLength={256}/>
      </label>
      {signup && <label>Confirm password
        <input name="confirm" type="password" autoComplete="new-password" required maxLength={256}/>
      </label>}
      {message && <p role="alert">{message}</p>}
      <button disabled={busy}>{signup?(busy?'Creating account…':'Create account'):(busy?'Signing in…':'Sign in')}</button>
      <p className="auth-switch">
        {signup?'Already have an account?':'New to ResearchForge?'}{' '}
        <button type="button" disabled={busy} onClick={()=>{setError('');setSignup(!signup)}}>
          {signup?'Sign in':'Sign up'}
        </button>
      </p>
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
