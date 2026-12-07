"""Convex polygon primitives used by placement and its viewport."""
import numpy as np


def _hull(points):
    points=sorted(set(map(tuple,points)))
    def half(seq):
        out=[]
        for v in seq:
            while len(out)>1 and np.cross(np.subtract(out[-1],out[-2]),np.subtract(v,out[-1]))<=0:out.pop()
            out.append(v)
        return out
    if len(points)<3:return np.array(points)
    return np.array(half(points)[:-1]+half(points[::-1])[:-1])

def polygon_distance(a,b):
    """Euclidean distance between convex projected parts, zero for touch/overlap."""
    a=_hull(a);b=_hull(b)
    separated=False
    for poly in (a,b):
        for edge in np.roll(poly,-1,axis=0)-poly:
            axis=np.array([-edge[1],edge[0]])
            if np.linalg.norm(axis)==0:continue
            av=a@axis;bv=b@axis
            if av.max()<bv.min() or bv.max()<av.min():separated=True
    if not separated:return 0.
    distances=[]
    for points,poly in ((a,b),(b,a)):
        for start,end in zip(poly,np.roll(poly,-1,axis=0)):
            edge=end-start;length=edge@edge
            alpha=np.clip((points-start)@edge/length,0,1) if length else np.zeros(len(points))
            distances.extend(np.linalg.norm(points-start-alpha[:,None]*edge,axis=1))
    return float(min(distances))

def region_planes(region):
    for start,end in zip(region,np.roll(region,-1,axis=0)):
        edge=end-start;normal=np.array([-edge[1],edge[0]])/np.linalg.norm(edge)
        yield normal,float(start@normal)

def _clip_polygon(polygon,normal,bound):
    out=[]
    for start,end in zip(polygon,np.roll(polygon,-1,axis=0)):
        a=float(start@normal-bound);b=float(end@normal-bound)
        if a>=0:out.append(start)
        if (a>=0)!=(b>=0):out.append(start+(end-start)*(a/(a-b)))
    return np.array(out)
