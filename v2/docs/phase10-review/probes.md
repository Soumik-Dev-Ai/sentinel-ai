Run from v2 with the locked Python environment using standard input. These diagnostic cases print observations and use no live provider. The scripted usage is synthetic.

```python
import os,tempfile
from pathlib import Path
with tempfile.TemporaryDirectory() as tmp:
    os.environ.update(HOME=tmp,USERPROFILE=tmp,PYTHON_DOTENV_DISABLED='1')
    from backend.verification.spec import compile_acceptance_spec
    from backend.verification.checks import evaluate_acceptance,gate_run_outcome
    from backend.eval_suite import EVAL_GOALS,compare_paired_runs
    ws=Path(tmp)
    (ws/'spec.md').write_text('wrong')
    for idx,stdout in [(8,''),(3,'30'),(None,'ok')]:
        g=EVAL_GOALS[idx] if idx!=None else dict(acceptance=['stdout contains ok','Explain this solution in French'])
        s=compile_acceptance_spec(g.get('acceptance',[]),outputs=g.get('outputs',[]))
        r=evaluate_acceptance(s,exec_ok=True,exit_code=0,stdout=stdout,stderr='',workspace=ws)
        print(g.get('id','mixed'),gate_run_outcome(exec_ok=True,exec_status='succeeded',report=r,spec=s),r.requires_human_review,[(e.kind,e.status) for e in r.checks])
    print(compare_paired_runs([dict(goal_id='g',self_correction_enabled=b,usage=({'total_cost_usd':1} if b else {'has_unknown_cost':True})) for b in [True,False]]))
    from backend.orchestrator.base import Agent,AgentContext,EventBus
    from backend.orchestrator.cost import CostTracker,TokenBudget
    from backend.llm.contracts import Reply
    class Fake:
        last_successful_provider='fake'
        last_successful_model='default'
        def chat(self,*args,**kw):
            print('requested cap',kw.get('max_tokens'),'reserved',cost.snapshot()['pending_reserved_tokens'])
            return Reply('done',None,'stop',{'input_tokens':5,'output_tokens':70})
    cost=CostTracker(budget=TokenBudget(max_total_tokens=44))
    ctx=AgentContext('goal',[],ws,Fake(),EventBus(),cost,None)
    try: Agent()._llm_chat(ctx,[{'role':'user','content':'hi'}],stream=False)
    except Exception as e: print(type(e).__name__)
    print('actual tokens',cost.snapshot()['total_tokens'])
    (ws/'input.txt').write_text('hello')
    s=compile_acceptance_spec([],inputs=['input.txt'])
    r=evaluate_acceptance(s,exec_ok=True,exit_code=0,stdout='',stderr='',workspace=ws)
    print('input only',r.verification,[(e.kind,e.status) for e in r.checks])
    import time
    from backend.llm.router import LLMRouter
    class Timeout:
        name='scripted'
        def chat(self,*args,**kwargs):
            raise TimeoutError('immediate')
    for cap in [.12,.32]:
        router=LLMRouter(providers=[Timeout()],provider_timeout=cap)
        start=time.monotonic()
        try: router.chat([{'role':'user','content':'hi'}])
        except Exception as exc: print('immediate timeout',cap,round(time.monotonic()-start,3),type(exc).__name__)
        finally: router.close()
```
