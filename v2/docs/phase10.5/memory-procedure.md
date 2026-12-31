Run from V2 with the locked Python interpreter on standard input. This measures initialization and two scoped counts on a disposable 100-record database. It also blocks a fake remote batch until the local insert returns.

```python
import os,tempfile,time,statistics,json,threading
from pathlib import Path
from unittest.mock import patch
with tempfile.TemporaryDirectory() as tmp:
    os.environ.update(HOME=tmp,USERPROFILE=tmp,PYTHON_DOTENV_DISABLED='1')
    for k in list(os.environ):
        if k.endswith(('_API_KEY','_AUTH_TOKEN')) or k=='TURSO_DATABASE_URL':os.environ.pop(k)
    from backend.memory.vector_store import VectorStoreManager,VectorStore
    from backend.db import turso
    from backend.orchestrator.pipeline import MultiAgentPipeline
    from backend.llm.router import LLMRouter
    root=Path(tmp)/'mem'
    store=VectorStore(persist_dir=root)
    for n in range(100):store.add("solved",str(n),"test",owner_id='alice')
    store.close()
    manager=VectorStoreManager()
    router=LLMRouter(providers=[])
    measured={}
    for method in ('reopen','managed'):
        times=[]
        for i in range(6):
            start=time.perf_counter()
            mem=manager.get(root) if method=='managed' else VectorStore(persist_dir=root)
            pipe=MultiAgentPipeline(router=router,memory=mem)
            assert pipe.memory.count(owner_id='alice')==100
            assert pipe.memory.count(owner_id='bob')==0
            times.append(round((time.perf_counter()-start)*1000,3))
            if method=='reopen':mem.close()
        measured[method]=dict(warmup_ms=times[0],samples_ms=times[1:],median_ms=statistics.median(times[1:]))
    manager.close_all()
    router.close()
    started=threading.Event()
    release=threading.Event()
    def slow(*a,**kw):
        started.set()
        assert release.wait(10)
        return []
    with patch.object(turso,"is_configured",return_value=True),patch.object(turso,"execute",return_value=[]),patch.object(turso,"execute_many",side_effect=slow):
        mem=manager.get(root)
        try:
            assert started.wait(6)
            began=time.perf_counter()
            mem.add('solved','next','entry',owner_id='alice')
            measured['add_during_blocked_remote_ms']=round((time.perf_counter()-began)*1000,3)
            assert mem.count(owner_id="alice")==101
        finally:
            release.set()
            manager.close_all()
    print(json.dumps(measured))
```
