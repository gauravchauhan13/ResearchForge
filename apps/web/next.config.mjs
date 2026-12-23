export default {
  async rewrites() {
    return [
      {source:'/api/projects',destination:'http://127.0.0.1:8000/projects'},
      {source:'/api/projects/:id',destination:'http://127.0.0.1:8000/projects/:id'}
    ]
  }
}
