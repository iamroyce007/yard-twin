import numpy as np, json
from scipy.optimize import least_squares
D={'Kwid':(3.731,1.579,1.474,2.422),'Kiger':(3.99,1.75,1.605,2.5),'Triber':(3.99,1.739,1.643,2.636),'Duster':(4.343,1.813,1.659,2.657)}
# hubs: view -> model -> (rear, front)
H={'34':{'Kwid':((205,581),(661,661)),'Kiger':((313,583),(705,631)),'Triber':((320,580),(738,641)),'Duster':((315,570),(731,629))},
 'rear34':{'Kwid':((581,693),(1057,609)),'Kiger':((552,635),(949,583)),'Triber':((552,641),(965,579)),'Duster':((542,627),(963,570))},
 'side':{'Kwid':((261,652),(996,653)),'Kiger':((317,606),(933,603)),'Triber':((321,613),(970,614)),'Duster':((309,603),(965,606))}}
# side view: tyre bottom y, radius px
R={'Kwid':(739,),'Kiger':(689,),'Triber':(688,),'Duster':(689,)}
ext={'Kwid':(113,1164),'Kiger':(179,1103),'Triber':(176,1108),'Duster':(131,1144)}
M=list(D); V=['side','34','rear34']
