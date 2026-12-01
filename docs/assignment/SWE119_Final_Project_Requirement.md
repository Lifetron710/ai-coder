# SWE 119 Final Project 

## **Instructions for Submission** 

This is a group assignment (4 members). Please make sure to register your group in the People > Final Project Group tab on Canvas by Nov 9, 2026 to ensure ample time for the project. You **must** be part of a group, and we will **not** assign groups automatically. Only one submission per group is required. You do **not** need to work with the same group members from A2. 

The four main deliverables for this project are: 

### 1. A single ZIP file of your team’s GitHub repository 

   - a. You must create a GitHub repository and share it with all group members and the TAs (chohn1@uci.edu and yunyad1@uci.edu). Be sure to do this, as we must see the commits each group member made to give out participation points. 

   - b. Click the green "Code" button in your repository and select "Download ZIP" to download a ZIP file of your repository. 

   - c. Each code file must include a comment at the top with your name and student ID. 

   - d. Make sure to write comments explaining each function/method implemented. 

### 2. Demo Video 

   - a. Record a full demo of your application. The video must be in .mp4 format. 

   - b. There is no length/voiceover requirement for the demo, but it should clearly show the process of: 

      - i. Taking in the assigned functional requirements through the GUI. 

      - ii. Generating the code and the corresponding test cases. 

      - iii. Show that the code runs properly, and the test cases are runnable. There should be at least 10 test cases, with at least eight of them passing. 

      - iv. Display the generated model usage tracking report. 

### 3. Written Report 

   - a. Write a minimum 2-page written report on the following topics: 

      - i. **Introduction** : Explain the purpose of the system. 
      - ii. **System design and workflow description** : How does the system parse the input? How does data flow through your system, taking which steps? 
      - iii. **Model roles and tools** : Explain the roles of each model, how responsibilities are delegated, and what tools they are using and why. How do you use MCP? 
      - iv. **Error handling** : What did you do to make sure your system is fault-tolerant? 
      - v. **Reflection** : Discuss limitations, challenges, and what went well/didn’t go well. 

   - b. Submit as a single PDF. 

## **Final Project: AI Coder** 

**Main goal** : Your main goal is to build a multi-agent system that uses the Model Context Protocol (MCP). The system should allow users to upload function requirements or code descriptions through a UI and generate corresponding executable code and test cases that can be run automatically via a script. 

## **Instructions on implementation details** : 

Select one software description from this <u>Google Sheet for your group to work on. This is a</u> first-come-first-serve, so sign up as soon as possible. Each software description can be chosen by only one group. After selecting a software description, list the requirements for building the software application and provide them as input to the multi-agent system that uses MCP. We do not provide any template code for this project. You are expected to collaborate within your group to design and implement the system. 

The core functionalities that must be included are: 

1. Multi-agent system with MCP integration 

   - a. Design and implement a multi-agent system that uses MCP for communication between agents. 

   - b. Define the roles of each agent, the tools they have access to, and the collaboration strategy amongst them. 

   - c. A README.md file on how to run your system. 

   - d. The system should be batteries-included. Please include the necessary tooling, servers, and clients required to support the MCP framework. We should be able to run your system using only the instructions you provided. 

2. User interface 

   - a. Receive the description and requirements that you signed up for. 

   - b. Return the code for the given application. The code should be runnable, clearly satisfying each input requirement. We do not look for the correctness of the generated code, so general bugginess is ok as long as every input requirement is satisfied. 

   - c. Return the test cases corresponding to the generated code. This should be runnable, and should pass with at least 80% accuracy, with a minimum of 10 test cases. 

   - d. Both b) and c) should come with an instruction on how to run them. 

3. Model usage tracking 

   - a. Track and report the usage of each model in the system. 

      - i. Number of API calls to each model 

      - ii. Total token used for each model 

   - b. The report should be in a format of JSON, with the following structure: {“model1”: {“numApiCalls”: number, “totalTokens”: number}, …} 

   - c. The tracking code should be clearly commented so that we can see how it is done. Please do not try to fabricate numbers. 

## **Helpful Guidelines to Complete Your Assignment** 

The grading criteria are available on the course Canvas page. You must include comments in the code to explain the purpose and key implementation details of each function or method. 

The project will be graded based on the code (the GitHub repository), the demo (an end-to-end demonstration of your system), and the written report. The peer review form is required, which will impact your grade at the end of the project in the form of a multiplier. This will range from x1 to x0, depending on your contribution. We will take a look at your project’s commit history.

You should **not** use Colab for this project, because it is difficult for us to track individual commits. You do not need to use Jupyter Notebook for this project, and we strongly recommend you to use vanilla Python files, due to this project’s more complicated requirements, especially around project structuring. Make sure that each function and method is well-commented. 

