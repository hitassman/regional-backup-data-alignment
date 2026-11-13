"""Minimal regression tests for source-survival and stage-end service semantics.

This is the experimental MILP representation, not a substitute for V2 replay.
"""
import highspy

def solve(energy, power_kw, duration_h, alive_at_end, require_working=False):
    h=highspy.Highs()
    h.setOptionValue("output_flag",False)
    I=highspy.HighsVarType.kInteger
    z=h.addVariable(lb=alive_at_end,ub=alive_at_end,type=I)
    x=h.addVariable(lb=1,ub=1,type=I)
    v=h.addVariable(lb=0,ub=1,type=I)
    h.addConstr(v<=z)
    h.addConstr(v<=x)
    h.addConstr(v>=z+x-1)
    spent=power_kw*duration_h
    big_m=energy+spent+2
    h.addConstr(spent<=energy-1e-7+big_m*(1-z))
    h.addConstr(spent>=energy-big_m*z)
    if require_working:h.addConstr(v>=1)
    h.run()
    return h.modelStatusToString(h.getModelStatus())

def run():
    cases=[
        ("fake premature death forbidden",10,1,1,0,False,False),
        ("alive before exhaustion permitted",10,1,1,1,False,True),
        ("death after exhaustion permitted",10,11,1,0,False,True),
        ("alive after exhaustion forbidden",10,11,1,1,False,False),
        ("depleted source not counted working",10,11,1,0,True,False),
    ]
    output=[]
    for label,E,P,dt,z,w,expected in cases:
        status=solve(E,P,dt,z,w)
        actual=status=="Optimal"
        assert actual==expected,(label,status,expected)
        output.append({"test":label,"passed":True,"status":status})
    print("REGRESSION_PASSED",output,flush=True)

if __name__=="__main__":run()
