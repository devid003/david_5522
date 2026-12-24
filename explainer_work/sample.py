"""Writes film.js with every layout, to look at the drawings without the AI:  python3 sample.py doodle 9:16 out_dir"""
import json, sys, os
look, aspect = sys.argv[1], sys.argv[2]
w, h = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}[aspect]
S = [
 dict(layout="act", bg="home", title="Why do cats land on their feet?", icon="cat", actor=dict(name="Ana", pose="think", mood="confused")),
 dict(layout="act", bg="street", actor=dict(name="Ana", pose="run", mood="scared"), say="Catch him!", icon="tree"),
 dict(layout="two", bg="office", a=dict(name="Ana", pose="shrug", mood="confused"), b=dict(name="Ben", pose="talk", mood="smug"), say_a="How does he do it?", say_b="It is all in the spine."),
 dict(layout="steps", bg="plain", title="Three moves", items=[dict(icon="eye", text="Eyes find the ground"), dict(icon="gear", text="The spine twists"), dict(icon="cat", text="Legs come out")]),
 dict(layout="big", bg="night", text="0.3 seconds", sub="to turn around", actor=dict(name="Ben", pose="cheer", mood="excited")),
 dict(layout="compare", bg="plain", title="Who falls better?", left=dict(icon="dog", label="Dogs", value=25, show="25%"), right=dict(icon="cat", label="Cats", value=90, show="90%")),
 dict(layout="chart", bg="plain", title="Speed while falling", points=[5, 30, 62, 78, 84], labels=["1", "2", "3", "4", "5"], note="Then it stays the same", actor=dict(name="Ana")),
 dict(layout="list", bg="school", title="Keep your cat safe", items=[dict(icon="house", text="Close the windows"), dict(icon="lock", text="Lock the balcony"), dict(icon="heart", text="Visit the vet")]),
 dict(layout="object", bg="lab", title="Inside the ear", icon="brain", labels=["Balance organ", "Very fast nerves", "No collarbone"]),
 dict(layout="act", bg="nature", actor=dict(name="Ben", pose="wave", mood="happy", prop="heart"), say="See you next time!"),
]
for i, s in enumerate(S): s.update(start=i * 3.0, end=i * 3.0 + 3.0)
film = dict(w=w, h=h, look=look, title="cats", total=len(S) * 3.0, scenes=S, captions=True, cast={"Ana": dict(hair="bun", haircolor="#4a3428", shirt="#ff8fc0"), "Ben": dict(hair="spiky", haircolor="#2f2a3d", shirt="#6cc3ff", tie="#ff5d5d")},
            words=[[i * .3, i * .3 + .28, x] for i, x in enumerate(("cats always land on their feet and this is how it works every time " * 7).split()[:98])])
film["groups"] = [[film["words"][i][0], film["words"][min(i + 3, 97)][1] + .02, film["words"][i:i + 4]] for i in range(0, 98, 4)]
open(os.path.join(sys.argv[3], "film.js"), "w").write("window.FILM=" + json.dumps(film) + ";")
