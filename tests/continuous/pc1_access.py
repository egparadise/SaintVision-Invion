"""S3, after PC5's four keys are made: PC1's first read once more, from NB-225a. The setup tool comes next and is not run here."""
from preparation import first_read, need, terminal

def first_access(ctx):
    from job_channels import hosted
    hosted()
    need(ctx.get("pc1_access")=="REMOVED" and ctx["pc1_first_key_enters"](ctx) is False,"PC1 is as the preparation day left it")
    src=ctx["preparation"]
    first_read(ctx,src,terminal(ctx,src))
    need(ctx["pc1_first_key_enters"](ctx) is True,"the registered key enters")
    ctx["pc1_access"]="REGISTERED"
    return True
