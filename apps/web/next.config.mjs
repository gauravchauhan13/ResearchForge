export default {
  async rewrites() {
    return [
      {source:'/api/auth/:action',destination:'http://127.0.0.1:8000/auth/:action'},
      {source:'/api/projects',destination:'http://127.0.0.1:8000/projects'},
      {source:'/api/projects/:id',destination:'http://127.0.0.1:8000/projects/:id'},
      {source:'/api/projects/:id/documents',destination:'http://127.0.0.1:8000/projects/:id/documents'},
      {source:'/api/projects/:id/datasets',destination:'http://127.0.0.1:8000/projects/:id/datasets'},
      {source:'/api/projects/:id/splits',destination:'http://127.0.0.1:8000/projects/:id/splits'},
      {source:'/api/projects/:id/splits/import',destination:'http://127.0.0.1:8000/projects/:id/splits/import'},
      {source:'/api/projects/:id/splits/:split/export',destination:'http://127.0.0.1:8000/projects/:id/splits/:split/export'},
      {source:'/api/projects/:id/experiments',destination:'http://127.0.0.1:8000/projects/:id/experiments'},
      {source:'/api/projects/:id/experiments/:experiment/:action',destination:'http://127.0.0.1:8000/projects/:id/experiments/:experiment/:action'},
      {source:'/api/projects/:id/research/answers',destination:'http://127.0.0.1:8000/projects/:id/research/answers'},
      {source:'/api/projects/:id/research/plans',destination:'http://127.0.0.1:8000/projects/:id/research/plans'},
      {source:'/api/projects/:id/research/search',destination:'http://127.0.0.1:8000/projects/:id/research/search'}
    ]
  }
}
