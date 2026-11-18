from datetime import datetime, timedelta, timezone
from uuid import uuid4
import pytest
from app import agents, tools
from app.evidence import capture_evidence, product_identity
@pytest.fixture(autouse=True)
def evidence_clock(monkeypatch):
    monkeypatch.setitem(globals(), "NOW", datetime.now(timezone.utc))
NAME='Acme Model X 16GB'
PID=product_identity(NAME)
URL='https://example.com/product'
def evidence(age=timedelta(),claim='16 GB'):
    return capture_evidence(PID,claim,URL,claim,claim,NOW-age).model_dump(mode='json')
def call(saved,criteria=None):
    return tools.Call(uuid4(),uuid4(),input={'agent.research':{'candidates':[dict(name=NAME,url=URL,price_inr=90,store='amazon',rating=4.2,rating_count=20)]},'_reuse':saved},requirements={'criteria':criteria or [{'name':'Memory','target':'32 GB','advisory':False}]})
def spec(e=None):
    return dict(criterion='Memory',value='16 GB',source_url=URL,evidence_quote='16 GB',status='supported',evidence=[e or evidence()])
def saved_specs(s):
    return {'agent.specs':{'products':[dict(name=NAME,product_id=PID,specs=[s])]}}
def test_specs_reuse_preserves_evidence_and_new_target(monkeypatch):
    monkeypatch.setattr(agents,'read_page',lambda *a:pytest.fail('must reuse supported spec'))
    c=call(saved_specs(spec()))
    result=agents.specs(agents.SpecsArgs(),c)
    assert result.reused_specs==1
    assert result.products[0].specs[0].evidence[0].retrieved_at==NOW
    c.input['agent.specs']=result.model_dump()
    assert agents.criterion_checks(c)[0][0].severity=='high'
@pytest.mark.parametrize('damage',['old','future','identity','quote','conflict'])
def test_invalid_specs_are_researched(monkeypatch,damage):
    e=evidence(timedelta(days=8) if damage=='old' else timedelta(seconds=-60) if damage=='future' else timedelta())
    if damage=='identity': e['product_id']='different'
    if damage=='quote': e['evidence_quote']='invented'
    s=spec(e)
    if damage=='conflict': s['status']='conflicting'
    fetched=[]
    monkeypatch.setattr(agents,'read_page',lambda *a:fetched.append(a) or '')
    monkeypatch.setattr(agents,'search_snippets',lambda *a,**k:{})
    monkeypatch.setattr(agents,'extract_specs',lambda name,identity,wanted,sources:[agents.Spec(criterion=n,value='unknown',source_url='') for n in wanted])
    r=agents.specs(agents.SpecsArgs(),call(saved_specs(s)))
    assert r.reused_specs==0
    assert fetched

def test_reviews_keep_current_rating(monkeypatch):
    point=dict(point='Comfortable',source_url=URL,evidence_quote='Comfortable',evidence=evidence(claim='Comfortable'))
    saved={'agent.review':{'products':[dict(name=NAME,product_id=PID,rating=5,rating_count=999,pros=[point],cons=[])]}}
    monkeypatch.setattr(agents,'read_page',lambda *a:pytest.fail('must reuse recent review'))
    r=agents.review(agents.ReviewArgs(),call(saved))
    assert r.reused_reviews==1
    assert r.products[0].rating==4.2
    assert r.products[0].rating_count==20

def test_research_excludes_whole_brand_only(monkeypatch):
    offers=[tools.Offer(name=n,store='amazon',price_inr=100,url=URL) for n in ['Acme Model X','Acmeish Model Y','Other Model Z']]
    monkeypatch.setattr(tools,'search_stores',lambda *a:tools.SearchResult(product='test',offers=offers,failed=[]))
    c=tools.Call(uuid4(),uuid4(),requirements={'excluded_brands':['ACME']})
    result=tools.research(tools.ResearchArgs(query='test'),c)
    assert [p.name for p in result.candidates]==['Acmeish Model Y','Other Model Z']

def test_only_missing_criteria_are_extracted(monkeypatch):
    requested=[]
    monkeypatch.setattr(agents,'read_page',lambda *a:'Fresh specifications')
    monkeypatch.setattr(agents,'search_snippets',lambda *a,**k:{})
    def extract(name,identity,wanted,sources):
        requested.extend(wanted)
        return [agents.Spec(criterion=n,value='unknown',source_url='') for n in wanted]
    monkeypatch.setattr(agents,'extract_specs',extract)
    c=call(saved_specs(spec()),[{'name':'Memory','target':'32 GB'},{'name':'Weight','target':'1 kg'}])
    r=agents.specs(agents.SpecsArgs(),c)
    assert requested==['Weight']
    assert [s.criterion for s in r.products[0].specs]==['Memory','Weight']
    assert r.reused_specs==1

@pytest.mark.parametrize('damage',['old','future','identity','quote'])
def test_invalid_reviews_are_researched(monkeypatch,damage):
    e=evidence(timedelta(days=2) if damage=='old' else timedelta(seconds=-60) if damage=='future' else timedelta(),claim='Comfortable')
    if damage=='identity': e['product_id']='different'
    if damage=='quote': e['evidence_quote']='invented'
    point=dict(point='Comfortable',source_url=URL,evidence_quote='Comfortable',evidence=e)
    saved={'agent.review':{'products':[dict(name=NAME,product_id=PID,pros=[point],cons=[])]}}
    fetched=[]
    monkeypatch.setattr(agents,'read_page',lambda *a,**k:fetched.append(a) or '')
    monkeypatch.setattr(agents,'search_snippets',lambda *a,**k:{})
    r=agents.review(agents.ReviewArgs(),call(saved))
    assert r.reused_reviews==0
    assert fetched

@pytest.mark.parametrize('exclude_offer',[False,True])
def test_decision_excludes_candidate_and_selected_offer(monkeypatch,exclude_offer):
    c=call({})
    c.requirements['excluded_brands']=['Acme']
    c.requirements['criteria']=[]
    other=dict(name='Other Model Y',url=URL+'/other',price_inr=120,store='amazon')
    if exclude_offer:
        c.input['agent.research']['candidates'][0]['name']='Allowed Model X'
        c.input['agent.price']={'prices':[{'name':'Allowed Model X','cheapest':dict(name=NAME,url=URL,price_inr=80,store='amazon')}]}
    c.input['agent.research']['candidates'].append(other)
    monkeypatch.setattr(agents,'ask_llm',lambda *a:agents.FoundDecision(pick=agents.FoundChoice(product=1,why=''),runners_up=[],caveats=[]))
    result=agents.decision(agents.DecisionArgs(),c)
    assert result.pick.name=='Other Model Y'
    assert any(i.issue=='Matches an excluded brand' for i in result.issues)

def test_price_fetches_current_offer_despite_saved_price(monkeypatch):
    c=call({'agent.price':{'prices':[{'name':NAME,'cheapest':{'price_inr':1}}]}})
    candidate=tools.Offer(**c.input['agent.research']['candidates'][0])
    c.input['agent.research']=tools.ResearchResult(query='test',stores=['amazon'],budget_inr=None,candidates=[candidate],failed=[],dropped=0).model_dump()
    current=candidate.model_copy(update={'price_inr':200,'observed_at':NOW})
    monkeypatch.setattr(tools,'search_stores',lambda *a:tools.SearchResult(product='test',offers=[current],failed=[]))
    monkeypatch.setattr(tools,'same_product',lambda *a:[])
    r=tools.price(tools.PriceArgs(),c)
    assert r.prices[0].cheapest.price_inr==200
    assert r.prices[0].cheapest.observed_at==NOW

def test_commercial_review_claims_are_not_reused():
    from app.reuse import reusable_reviews
    point=dict(point='Price is INR 100',evidence=evidence(claim='Price is INR 100'))
    saved={'_reuse':{'agent.review':{'products':[dict(product_id=PID,pros=[point],cons=[])]}}}
    assert reusable_reviews(saved,PID)['pros']==[]

def test_requirements_text_includes_advisory_preferences_and_priorities():
    c=tools.Call(uuid4(),uuid4(),requirements={'preferred_brands':['Sony'],'excluded_brands':['Acme'], 'priorities':['battery life','comfort']})
    text=agents.requirements_text(c)
    assert 'Sony' in text
    assert 'Acme' in text
    assert 'battery life, comfort' in text
    assert 'advisory' in text.lower()
