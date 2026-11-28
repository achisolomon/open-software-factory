# Golden Terraform plan files

Real saved plans and init records from Terraform 1.16.6, used by `tests/test_approvals_hook.py` to check the
plan reader in `plugin/hooks/approvals.py`. Made with `CHECKPOINT_DISABLE=1`, the local backend, no providers and
no network. Nothing in these files holds a user name, host name or absolute path; a test scans for that.

`main.tf` (used for `dev` and `override`), one item per line, with a trailing newline:

```
terraform {
  backend "local" {
    path = "dev.tfstate"
  }
}
output "x" {
  value = 1
}
```

| File | How it was made |
|---|---|
| `dev.tfplan`, `dev.terraform.tfstate` | In a folder holding `main.tf`: `terraform init -input=false`, then `terraform plan -out=tfplan`. The init record is `{"type":"local","config":{"path":"dev.tfstate","workspace_dir":null},"hash":2664254278}`. The plan workspace is `default`. |
| `override.tfplan`, `override.terraform.tfstate` | The same `main.tf`: `terraform init -input=false -backend-config=path=prod.tfstate`, `terraform workspace new staging`, `terraform plan -out=tfplan`. The record holds path `prod.tfstate` with the code-only hash 2664254278 (the hash recomputed from the stored config is 1364368141). The plan workspace is `staging`. |
| `implicit.tfplan`, `implicit.main.tf` | A folder whose `main.tf` is only the `output` block, with no `init` run, so no `.terraform/terraform.tfstate` exists. `terraform plan -out=tfplan`. The plan holds the implicit local backend with an all-null config. |

Copy a `*.terraform.tfstate` to `<folder>/.terraform/terraform.tfstate` and a `*.tfplan` to `<folder>/tfplan`
to use them.
