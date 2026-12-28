
import os

# 0_47_15: os testes não usam o ponto de retorno em disco (senão um resultado antigo poderia esconder uma falha)
os.environ.setdefault("UCD_MESH_CACHE", "0")
