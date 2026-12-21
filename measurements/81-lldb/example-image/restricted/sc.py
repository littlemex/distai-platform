import sys,yaml
d=yaml.safe_load(open(sys.argv[1]))
s=d['spec']
s['automountServiceAccountToken']=False
s['securityContext']={'runAsNonRoot':True,'runAsUser':1000,'runAsGroup':1000,'seccompProfile':{'type':'RuntimeDefault'}}
for c in s['containers']:
    c['securityContext']={'allowPrivilegeEscalation':False,'capabilities':{'drop':['ALL']}}
print(yaml.safe_dump(d,sort_keys=False))
