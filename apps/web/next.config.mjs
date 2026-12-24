const container=process.env.RF_CONTAINER_BUILD==='1'
const api=container?'http://api:8000':'http://127.0.0.1:8000'
const onVercel=process.env.VERCEL==='1'

export default {
  ...(container?{output:'standalone'}:{}),
  poweredByHeader:false,
  // Allow a 12 MiB ZIP plus multipart framing and a plan with one revision.
  experimental:{proxyClientMaxBodySize:16*1024*1024,proxyTimeout:90000},
  async headers(){
    return [
      {source:'/:path*',headers:[
        {key:'X-Content-Type-Options',value:'nosniff'},
        {key:'Referrer-Policy',value:'same-origin'},
        {key:'Content-Security-Policy',value:"frame-ancestors 'none'; base-uri 'self'; object-src 'none'"},
      ]},
      {source:'/api/:path*',headers:[{key:'Cache-Control',value:'private, no-store'}]},
    ]
  },
  async rewrites() {
    if(onVercel) return []
    return [
      {source:'/api/auth/:action',destination:api+'/auth/:action'},
      {source:'/api/projects',destination:api+'/projects'},
      {source:'/api/projects/:id',destination:api+'/projects/:id'},
      {source:'/api/projects/:id/documents',destination:api+'/projects/:id/documents'},
      {source:'/api/projects/:id/datasets',destination:api+'/projects/:id/datasets'},
      {source:'/api/projects/:id/splits',destination:api+'/projects/:id/splits'},
      {source:'/api/projects/:id/splits/import',destination:api+'/projects/:id/splits/import'},
      {source:'/api/projects/:id/splits/:split/export',destination:api+'/projects/:id/splits/:split/export'},
      {source:'/api/projects/:id/experiments',destination:api+'/projects/:id/experiments'},
      {source:'/api/projects/:id/experiments/:experiment/:action',destination:api+'/projects/:id/experiments/:experiment/:action'},
      {source:'/api/projects/:id/research/answers',destination:api+'/projects/:id/research/answers'},
      {source:'/api/projects/:id/research/plans',destination:api+'/projects/:id/research/plans'},
      {source:'/api/projects/:id/research/search',destination:api+'/projects/:id/research/search'}
    ]
  }
}
