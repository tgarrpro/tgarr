"""Settings endpoints; mount only behind tgarr's normal administrator guard."""
import json
from fastapi import APIRouter,Request
from fastapi.responses import JSONResponse
import debrid_config


def router(pool):
    api=APIRouter(prefix='/api/debrid')

    @api.get('/settings')
    async def settings():
        async with pool().acquire() as conn: cfg=await debrid_config.load_all(conn)
        return JSONResponse(debrid_config.public_all(cfg),headers={'Cache-Control':'no-store'})

    @api.post('/settings')
    async def save(request:Request):
        try:
            size=0; chunks=[]
            async for chunk in request.stream():
                size+=len(chunk)
                if size>8192: raise ValueError('body too large')
                chunks.append(chunk)
            data=json.loads(b''.join(chunks))
            async with pool().acquire() as conn: result=await debrid_config.save_all(conn,data)
            return JSONResponse(result,headers={'Cache-Control':'no-store'})
        except (ValueError,TypeError,UnicodeError):
            return JSONResponse({'error':'invalid settings'},status_code=400,headers={'Cache-Control':'no-store'})
    return api
