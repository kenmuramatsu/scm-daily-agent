"""Sparse MILP builder, using scipy.optimize.milp (HiGHS)."""
import math
import numpy as np
from scipy.optimize import milp, Bounds, LinearConstraint
from scipy.sparse import coo_matrix
class Model:
    def __init__(self):
        self.names=[]; self.c=[]; self.lb=[]; self.ub=[]; self.integer=[]; self.rows=[]; self.lo=[]; self.hi=[]
    def var(self,key, *,cost=0,lb=0,ub=math.inf,integer=False):
        i=len(self.names); self.names.append(key); self.c.append(cost);self.lb.append(lb);self.ub.append(ub);self.integer.append(int(integer));return i
    def constraint(self,row,lo=-math.inf,hi=math.inf):
        self.rows.append({i:v for i,v in row.items() if abs(v)>1e-12});self.lo.append(lo);self.hi.append(hi)
    def solve(self,seconds=60,mip_gap=0.0):
        ri=[];ci=[];v=[]
        for j,row in enumerate(self.rows):
            for k,c in row.items(): ri.append(j);ci.append(k);v.append(c)
        a=coo_matrix((v,(ri,ci)),shape=(len(self.rows),len(self.names))).tocsc()
        return milp(np.asarray(self.c),integrality=np.asarray(self.integer),bounds=Bounds(self.lb,self.ub),
                    constraints=LinearConstraint(a,self.lo,self.hi),options={"time_limit":float(seconds),"mip_rel_gap":float(mip_gap)})
