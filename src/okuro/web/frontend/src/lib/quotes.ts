/**
 * Curated quote pool for PULSE ambient display.
 *
 * Two pools: 'contemplative' (shown when idle) and 'active' (during execution).
 * Rotates every ~45 seconds in the PULSE sidebar.
 */

export interface Quote {
  text: string;
  author: string;
  pool: "contemplative" | "active";
}

export const QUOTES: Quote[] = [
  // — Contemplative (idle) —
  { text: "The best way to predict the future is to invent it.", author: "Alan Kay", pool: "contemplative" },
  { text: "Simplicity is the ultimate sophistication.", author: "Leonardo da Vinci", pool: "contemplative" },
  { text: "We shape our tools, and thereafter our tools shape us.", author: "Marshall McLuhan", pool: "contemplative" },
  { text: "The purpose of a system is what it does.", author: "Stafford Beer", pool: "contemplative" },
  { text: "In the beginner's mind there are many possibilities, in the expert's mind there are few.", author: "Shunryu Suzuki", pool: "contemplative" },
  { text: "Everything should be made as simple as possible, but not simpler.", author: "Albert Einstein", pool: "contemplative" },
  { text: "The map is not the territory.", author: "Alfred Korzybski", pool: "contemplative" },
  { text: "Form follows function.", author: "Louis Sullivan", pool: "contemplative" },
  { text: "A complex system that works is invariably found to have evolved from a simple system that worked.", author: "John Gall", pool: "contemplative" },
  { text: "The only way to go fast is to go well.", author: "Robert C. Martin", pool: "contemplative" },
  { text: "Perfection is achieved not when there is nothing more to add, but when there is nothing left to take away.", author: "Antoine de Saint-Exupery", pool: "contemplative" },
  { text: "The limits of my language mean the limits of my world.", author: "Ludwig Wittgenstein", pool: "contemplative" },
  { text: "All models are wrong, but some are useful.", author: "George Box", pool: "contemplative" },
  { text: "The best time to plant a tree was 20 years ago. The second best time is now.", author: "Chinese proverb", pool: "contemplative" },
  { text: "Less, but better.", author: "Dieter Rams", pool: "contemplative" },
  { text: "Design is not just what it looks like. Design is how it works.", author: "Steve Jobs", pool: "contemplative" },
  { text: "The details are not the details. They make the design.", author: "Charles Eames", pool: "contemplative" },
  { text: "Any sufficiently advanced technology is indistinguishable from magic.", author: "Arthur C. Clarke", pool: "contemplative" },
  { text: "The medium is the message.", author: "Marshall McLuhan", pool: "contemplative" },
  { text: "There is nothing so useless as doing efficiently that which should not be done at all.", author: "Peter Drucker", pool: "contemplative" },
  { text: "Order is not pressure which is imposed on society from without, but an equilibrium which is set up from within.", author: "Jose Ortega y Gasset", pool: "contemplative" },
  { text: "The whole is greater than the sum of its parts.", author: "Aristotle", pool: "contemplative" },
  { text: "What I cannot create, I do not understand.", author: "Richard Feynman", pool: "contemplative" },
  { text: "Good design is as little design as possible.", author: "Dieter Rams", pool: "contemplative" },

  // Designers, architects, artists — systems, tools, craft.
  { text: "You never change things by fighting the existing reality. To change something, build a new model that makes the existing model obsolete.", author: "Buckminster Fuller", pool: "contemplative" },
  { text: "We are called to be architects of the future, not its victims.", author: "Buckminster Fuller", pool: "contemplative" },
  { text: "When I am working on a problem, I never think about beauty. But when I have finished, if the solution is not beautiful, I know it is wrong.", author: "Buckminster Fuller", pool: "contemplative" },
  { text: "A house is a machine for living in.", author: "Le Corbusier", pool: "contemplative" },
  { text: "Space and light and order. Those are the things that men need just as much as they need bread or a place to sleep.", author: "Le Corbusier", pool: "contemplative" },
  { text: "Even a brick wants to be something.", author: "Louis Kahn", pool: "contemplative" },
  { text: "Less is more.", author: "Mies van der Rohe", pool: "contemplative" },
  { text: "God is in the details.", author: "Mies van der Rohe", pool: "contemplative" },
  { text: "Complicating is easy, simplifying is difficult.", author: "Bruno Munari", pool: "contemplative" },
  { text: "Simplicity is not the goal. It is the by-product of a good idea and modest expectations.", author: "Paul Rand", pool: "contemplative" },
  { text: "Simplicity is not the absence of clutter; that is a consequence of simplicity.", author: "Jony Ive", pool: "contemplative" },
  { text: "Design dissolves in behavior.", author: "Naoto Fukasawa", pool: "contemplative" },
  { text: "Always design a thing by considering it in its next larger context — a chair in a room, a room in a house, a house in an environment, an environment in a city plan.", author: "Eero Saarinen", pool: "contemplative" },
  { text: "Simple is not easy.", author: "Josef Albers", pool: "contemplative" },
  { text: "Art is the concrete representation of our most subtle feelings.", author: "Agnes Martin", pool: "contemplative" },
  { text: "The essence of the independent mind lies not in what it thinks, but in how it thinks.", author: "Christopher Hitchens", pool: "contemplative" },
  { text: "Design is the silent ambassador of your brand.", author: "Paul Rand", pool: "contemplative" },
  { text: "Design is thinking made visual.", author: "Saul Bass", pool: "contemplative" },

  // Systems, evidence, attention, perspective.
  { text: "The first principle is that you must not fool yourself — and you are the easiest person to fool.", author: "Richard Feynman", pool: "contemplative" },
  { text: "The greatest obstacle to discovery is not ignorance — it is the illusion of knowledge.", author: "Daniel J. Boorstin", pool: "contemplative" },
  { text: "Have you ever noticed that anybody driving slower than you is an idiot, and anyone going faster than you is a maniac?", author: "George Carlin", pool: "contemplative" },
  { text: "Every system is perfectly designed to get the results it gets.", author: "Paul Batalden", pool: "contemplative" },
  { text: "A system is never the sum of its parts; it's the product of their interactions.", author: "Russell Ackoff", pool: "contemplative" },
  { text: "A wealth of information creates a poverty of attention.", author: "Herbert A. Simon", pool: "contemplative" },
  { text: "Clutter and confusion are failures of design, not attributes of information.", author: "Edward Tufte", pool: "contemplative" },
  { text: "White space is to be regarded as an active element, not a passive background.", author: "Jan Tschichold", pool: "contemplative" },
  { text: "The grid system is an aid, not a guarantee.", author: "Josef Müller-Brockmann", pool: "contemplative" },
  { text: "Conceptual integrity is the most important consideration in system design.", author: "Fred Brooks", pool: "contemplative" },
  { text: "Every application has an inherent amount of irreducible complexity. The only question is who will have to deal with it.", author: "Larry Tesler", pool: "contemplative" },
  { text: "When we design for disability first, we often stumble upon solutions that are better than when we design for the norm.", author: "Elise Roy", pool: "contemplative" },
  { text: "The world needs all kinds of minds.", author: "Temple Grandin", pool: "contemplative" },
  { text: "Point of view is worth 80 IQ points.", author: "Alan Kay", pool: "contemplative" },
  { text: "All buildings are predictions. All predictions are wrong.", author: "Stewart Brand", pool: "contemplative" },
  { text: "What you see is all there is.", author: "Daniel Kahneman", pool: "contemplative" },
  { text: "Simplicity does not precede complexity, but follows it.", author: "Alan Perlis", pool: "contemplative" },
  { text: "Organizations which design systems are constrained to produce designs which are copies of their communication structures.", author: "Melvin Conway", pool: "contemplative" },
  { text: "If you can design one thing, you can design everything.", author: "Massimo Vignelli", pool: "contemplative" },

  // Limits of the human mind, systems, design, constraints (web-researched 2026-10-01).
  { text: "Memory works a little bit more like a Wikipedia page: You can go in there and change it, but so can other people.", author: "Elizabeth Loftus", pool: "contemplative" },
  { text: "There is, it seems, no mechanism in the mind or the brain for ensuring the truth … of our recollections.", author: "Oliver Sacks", pool: "contemplative" },
  { text: "Although what we know is often perceptible to us, even the broad outlines of what we don't know are all too often completely invisible.", author: "David Dunning", pool: "contemplative" },
  { text: "The feelings of knowing, correctness, conviction, and certainty aren't deliberate conclusions and conscious choices. They are mental sensations that happen to us.", author: "Robert A. Burton", pool: "contemplative" },
  { text: "…trails that are not frequently followed are prone to fade, items are not fully permanent, memory is transitory.", author: "Vannevar Bush", pool: "contemplative" },
  { text: "…ignorance more frequently begets confidence than does knowledge…", author: "Charles Darwin", pool: "contemplative" },
  { text: "Left to itself every mental content gradually loses its capacity for being revived…", author: "Hermann Ebbinghaus", pool: "contemplative" },
  { text: "…in the modern world the stupid are cocksure while the intelligent are full of doubt.", author: "Bertrand Russell", pool: "contemplative" },
  { text: "Remember, always, that everything you know, and everything everyone knows, is only a model.", author: "Donella Meadows", pool: "contemplative" },
  { text: "Each pattern describes a problem which occurs over and over again … and then describes the core of the solution to that problem.", author: "Christopher Alexander", pool: "contemplative" },
  { text: "The elementary unit of information is a difference which makes a difference.", author: "Gregory Bateson", pool: "contemplative" },
  { text: "The most profound technologies are those that disappear.", author: "Mark Weiser", pool: "contemplative" },
  { text: "All technology is assistive technology.", author: "Sara Hendren", pool: "contemplative" },
  { text: "An interface is humane if it is responsive to human needs and considerate of human frailties.", author: "Jef Raskin", pool: "contemplative" },
  { text: "The enemy of art is the absence of limitations.", author: "Orson Welles", pool: "contemplative" },
  { text: "Whatever diminishes constraint, diminishes strength.", author: "Igor Stravinsky", pool: "contemplative" },
  { text: "Creativity loves constraints, but they must be balanced with a healthy disregard for the impossible.", author: "Marissa Mayer", pool: "contemplative" },
  { text: "Telling yourself you have all the time in the world, all the money in the world, all the colors in the palette … that just kills creativity.", author: "Jack White", pool: "contemplative" },
  { text: "… everyone likes hard challenging things to do. But they have to be the right things …", author: "Seymour Papert", pool: "contemplative" },

  // Funny — artists and other crazy ones.
  { text: "My ambition is handicapped by my laziness.", author: "Charles Bukowski", pool: "contemplative" },
  { text: "…I say there is more stupidity than hydrogen, and that is the basic building block of the universe.", author: "Frank Zappa", pool: "contemplative" },
  { text: "I can resist everything except temptation.", author: "Oscar Wilde", pool: "contemplative" },
  { text: "I don't want to belong to any club that will accept me as a member.", author: "Groucho Marx", pool: "contemplative" },
  { text: "I haven't slept for ten days, because that would be too long.", author: "Mitch Hedberg", pool: "contemplative" },
  { text: "Everywhere is walking distance if you've got the time.", author: "Steven Wright", pool: "contemplative" },
  { text: "It's never too late to have a happy childhood.", author: "Tom Robbins", pool: "contemplative" },
  { text: "Die Zukunft war früher auch besser.", author: "Karl Valentin", pool: "contemplative" },
  { text: "There's never enough time to do all the nothing you want.", author: "Bill Watterson", pool: "contemplative" },

  // — Active (during execution) —
  { text: "Move fast and fix things.", author: "okuro", pool: "active" },
  { text: "Pay attention to what users do, not what they say.", author: "Jakob Nielsen", pool: "active" },
  { text: "Simplicity is prerequisite for reliability.", author: "Edsger Dijkstra", pool: "active" },
  { text: "Creators need an immediate connection to what they create.", author: "Bret Victor", pool: "active" },
  { text: "Data dominates. If you've chosen the right data structures, the algorithms will almost always be self-evident.", author: "Rob Pike", pool: "active" },
  { text: "The purpose of computing is insight, not numbers.", author: "Richard Hamming", pool: "active" },
  { text: "About 85 per cent of my “thinking” time was spent getting into a position to think…", author: "J. C. R. Licklider", pool: "active" },
  { text: "It always takes longer than you expect, even when you take into account Hofstadter's Law.", author: "Douglas Hofstadter", pool: "active" },
  { text: "Before you disturb the system in any way, watch how it behaves.", author: "Donella Meadows", pool: "active" },
  { text: "It is more important for a module to have a simple interface than a simple implementation.", author: "John Ousterhout", pool: "active" },
  { text: "Today's problems come from yesterday's “solutions.”", author: "Peter Senge", pool: "active" },
  { text: "Technology should require the smallest possible amount of attention.", author: "Amber Case", pool: "active" },
  { text: "Rule of thumb: if you think something is clever and sophisticated beware—it is probably self-indulgence.", author: "Don Norman", pool: "active" },
  { text: "Solve for one, extend to many.", author: "Kat Holmes", pool: "active" },
  { text: "Early on, all of our movies suck; our job is to make them go from suck to not-suck.", author: "Ed Catmull", pool: "active" },
  { text: "Live in the future, then build what's missing.", author: "Paul Graham", pool: "active" },
  { text: "We had to find a way and we did … there was no choice but to be pioneers.", author: "Margaret Hamilton", pool: "active" },
  { text: "Make it work, make it right, make it fast.", author: "Kent Beck", pool: "active" },
  { text: "Measure twice, cut once.", author: "proverb", pool: "active" },
  { text: "Programs must be written for people to read, and only incidentally for machines to execute.", author: "Abelson & Sussman", pool: "active" },
  { text: "Talk is cheap. Show me the code.", author: "Linus Torvalds", pool: "active" },
  { text: "The function of good software is to make the complex appear simple.", author: "Grady Booch", pool: "active" },
  { text: "First, solve the problem. Then, write the code.", author: "John Johnson", pool: "active" },
  { text: "Controlling complexity is the essence of computer programming.", author: "Brian Kernighan", pool: "active" },
  { text: "Code is like humor. When you have to explain it, it's bad.", author: "Cory House", pool: "active" },
  { text: "The art of programming is the art of organizing complexity.", author: "Edsger Dijkstra", pool: "active" },
  { text: "Before software can be reusable it first has to be usable.", author: "Ralph Johnson", pool: "active" },
  { text: "Any fool can write code that a computer can understand. Good programmers write code that humans can understand.", author: "Martin Fowler", pool: "active" },
  { text: "Debugging is twice as hard as writing the code in the first place.", author: "Brian Kernighan", pool: "active" },
  { text: "It's not a bug. It's an undocumented feature.", author: "anonymous", pool: "active" },
  { text: "The most dangerous phrase in the language is: We've always done it this way.", author: "Grace Hopper", pool: "active" },
  { text: "Weeks of coding can save you hours of planning.", author: "anonymous", pool: "active" },
  { text: "One of my most productive days was throwing away 1000 lines of code.", author: "Ken Thompson", pool: "active" },
  { text: "Premature optimization is the root of all evil.", author: "Donald Knuth", pool: "active" },
  { text: "Shipping beats perfection.", author: "okuro", pool: "active" },

  // Design + architecture thinkers on doing the work.
  { text: "Don't fight forces, use them.", author: "Buckminster Fuller", pool: "active" },
  { text: "Design depends largely on constraints.", author: "Charles Eames", pool: "active" },
  { text: "Good design is unobtrusive.", author: "Dieter Rams", pool: "active" },
  { text: "An architect's most useful tools are an eraser at the drafting board, and a wrecking bar at the site.", author: "Frank Lloyd Wright", pool: "active" },

  // Funny — artists and other crazy ones.
  { text: "I love deadlines. I love the whooshing noise they make as they go by.", author: "Douglas Adams", pool: "active" },
  { text: "We are stuck with technology when what we really want is just stuff that works.", author: "Douglas Adams", pool: "active" },
  { text: "Real stupidity beats artificial intelligence every time.", author: "Terry Pratchett", pool: "active" },
  { text: "When the going gets weird, the weird turn pro.", author: "Hunter S. Thompson", pool: "active" },
  { text: "Don't be afraid of perfection. You will never attain it!", author: "Salvador Dalí", pool: "active" },
  { text: "Progress is not possible without deviation.", author: "Frank Zappa", pool: "active" },
  { text: "I think somebody should be able to do all my paintings for me.", author: "Andy Warhol", pool: "active" },
  { text: "Hard work is simply the refuge of people who have nothing whatever to do.", author: "Oscar Wilde", pool: "active" },
  { text: "They say that I have no hits and that I'm difficult to work with. And they say that like it's a bad thing.", author: "Tom Waits", pool: "active" },
  { text: "If you don't call it art, you're likely to get a better result.", author: "Brian Eno", pool: "active" },
  { text: "Almost nobody knows what they're doing or what they're talking about.", author: "John Cleese", pool: "active" },
];

const contemplative = QUOTES.filter((q) => q.pool === "contemplative");
const active = QUOTES.filter((q) => q.pool === "active");

/** Pick a random quote from the appropriate pool. */
export function pickQuote(isActive: boolean): Quote {
  const pool = isActive ? active : contemplative;
  return pool[Math.floor(Math.random() * pool.length)]!;
}
