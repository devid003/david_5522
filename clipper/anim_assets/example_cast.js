const CAST={david:{cols:'navy',hat:'salakot'},juana:{cols:['#e0567a','#e0567a'],hat:'longhair'},eng:{cols:'yellow',hat:'hardhat'},kid:{cols:'green',hat:'cap'}};
const SHOTS=[];
SHOTS.push({start:0,end:3,tr:'cut',draw(ctx,lt,t){applyCam(ctx,{x:540,y:960,z:1,r:0},1);drawSky(ctx,'#ffb27a','#ffe3b0');drawGround(ctx,1150,'grass',t);
 actor(ctx,CAST.david,{x:200,y:1380,s:430,pose:'walk',t});actor(ctx,CAST.juana,{x:420,y:1380,s:400,pose:'talk',t});
 actor(ctx,CAST.eng,{x:640,y:1380,s:430,pose:'point',t});actor(ctx,CAST.kid,{x:860,y:1380,s:330,pose:'cheer',t});}});
